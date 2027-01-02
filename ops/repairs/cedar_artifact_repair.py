#!/usr/bin/env python3
"""Repair a defect across a population of stored CEDAR artifacts, one verbatim write at a time.

A repair here is a transform narrow enough to state as an invariant: it changes exactly the thing it
names and provably nothing else. Each artifact is fetched, transformed, checked against that
invariant, validated by ``cedar-model-validation-library``, and only then written back with
``PUT ?verbatim=true``, which stores the body as supplied. The artifact therefore keeps its
identifier, provenance timestamps, version, publication status and every child identifier, and the
unrelated normalization an ordinary update performs never runs.

Two repairs are implemented. ``empty-derived-from`` deletes every ``pav:derivedFrom`` whose value is
the empty string, at the root and at every depth: the key is optional, so absence is how an artifact
that was derived from nothing says so, while the empty string is the same claim in a form the model
cannot read. ``mint-child-ids`` gives every child whose own ``@id`` is missing or not an absolute IRI
a fresh one under the prefix its type requires, which is what the server does on an ordinary write
and cannot do on a verbatim one. Neither touches anything an instance refers to.

Repairs compose, and for some artifacts they must. A child identifier the server would have to mint
makes it refuse the verbatim write outright, so an artifact carrying that defect alongside another
cannot be fixed by either repair alone: one leaves the artifact invalid, the other cannot be written.
Naming both applies them in one write, each stage answering to its own invariant.

Targets come from an earlier ``cedar_artifact_validation_audit.py`` run rather than a fresh walk:
the audit already knows which artifacts carry the condition. ``--condition`` narrows the target set
when a chain's conditions between them name more artifacts than the job needs.

    export CEDAR_API_KEY=...
    python3 ops/repairs/cedar_artifact_repair.py --from-records production-validation.jsonl   # dry run
    python3 ops/repairs/cedar_artifact_repair.py --from-records production-validation.jsonl --limit 5 --apply
    python3 ops/repairs/cedar_artifact_repair.py --from-records production-validation.jsonl --apply
    python3 ops/repairs/cedar_artifact_repair.py --from-records production-validation.jsonl \
      --repair mint-child-ids,empty-derived-from --condition child-id-unusable --apply

Dry run is the default and issues no writes. ``--apply`` needs the WRITE_ARTIFACT_VERBATIM
permission, which the ``artifactPrivilegedAdministrator`` role carries. Every artifact's stored body
is saved before it is written, so any write can be undone from the pre-image.

Requires JDK 21 and a built cedar-model-validation-library; ops/artifacts/cedar_validate.sh resolves both.
"""

from __future__ import annotations


import argparse
import collections
import copy
import hashlib
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait, FIRST_COMPLETED
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

# The audit and its REST client live in the sibling artifacts directory.
OPS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(OPS / "artifacts"))
import cedar_artifact_rest_audit as rest  # noqa: E402
import cedar_artifact_validation_audit as audit  # noqa: E402

DERIVED_FROM = "pav:derivedFrom"
AT_ID = "@id"
AT_TYPE = "@type"
AT_VALUE = "@value"
ELEMENT_AT_TYPE = "https://schema.metadatacenter.org/core/TemplateElement"
FIELD_AT_TYPE = "https://schema.metadatacenter.org/core/TemplateField"
# The path segment an identifier carries for each kind of child. A static field is a field here: only
# the element case picks a different prefix, which mirrors ModelUtil.childResourceType.
ELEMENT_SEGMENT = "template-elements/"
FIELD_SEGMENT = "template-fields/"
ROOT_SEGMENTS = ("templates/", "template-elements/", "template-fields/", "template-instances/")
# Where a child's property IRI is minted from. Unlike an artifact identifier this is a CEDAR-wide
# namespace rather than a per-deployment one, so it is the same constant the server holds.
PROPERTY_IRI_PREFIX = "https://schema.metadatacenter.org/properties/"
UUID_PATTERN = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
OUTCOMES = ("repaired", "would-repair", "already-clean", "still-invalid", "invariant-failed",
            "transform-refused", "graph-provenance-held", "fractional-number-held", "fetch-failed",
            "write-failed")
DEFAULT_PROGRESS_EVERY = 100
DEFAULT_PROGRESS_SECONDS = 30
DEFAULT_WORKERS = 4


# --------------------------------------------------------------------------------------------------
# The repairs
# --------------------------------------------------------------------------------------------------


def strip_empty_derived_from(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Delete every empty-string ``pav:derivedFrom``, and say where each one was.

    A value that is present and non-empty is left exactly as stored, even when it is unusable: this
    repair speaks only for the empty case, and a second run over a repaired artifact finds nothing.
    """
    removed: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            result = {}
            for name, value in node.items():
                if name == DERIVED_FROM and value == "":
                    removed.append({"path": f"{path}/{rest.json_pointer_component(name)}",
                                    "replaced": value, "wrote": None})
                    continue
                result[name] = walk(value, f"{path}/{rest.json_pointer_component(name)}")
            return result
        if isinstance(node, list):
            return [walk(value, f"{path}/{index}") for index, value in enumerate(node)]
        return node

    return walk(copy.deepcopy(artifact), ""), removed


STANDALONE_REQUIREMENT = "/_valueConstraints/requiredValue"
STANDALONE_RECOMMENDATION = "/_valueConstraints/recommendedValue"


def clear_standalone_requirement(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Clear a field's own requirement and recommendation, and say where each one was.

    Whether a field is required or recommended is what a template or an element says of its child,
    so a field written on its own is neither. The meta-schema requires every field to state
    ``requiredValue``, so a requirement is cleared to ``false`` rather than removed; a recommendation,
    which the meta-schema does not require, is removed. A child's requirement is its own document's
    and is never touched here, since this repair reads only a field artifact's root.
    """
    repaired = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    constraints = repaired.get("_valueConstraints") if isinstance(repaired, dict) else None
    if isinstance(constraints, dict):
        if constraints.get("requiredValue") is True:
            constraints["requiredValue"] = False
            changes.append({"path": STANDALONE_REQUIREMENT, "replaced": True, "wrote": False})
        if constraints.get("recommendedValue") is True:
            del constraints["recommendedValue"]
            changes.append({"path": STANDALONE_RECOMMENDATION, "replaced": True, "wrote": None})
    return repaired, changes


def only_cleared_standalone_requirement(before: Any, after: Any, path: str = "") -> Optional[str]:
    """The invariant: the root requirement went from true to false, the recommendation was removed, and nothing else changed."""
    for where, was, now in differences(before, after, path):
        if where == STANDALONE_REQUIREMENT and was is True and now is False:
            continue
        if where == STANDALONE_RECOMMENDATION and was is True and now is ABSENT:
            continue
        return where or "/"
    return None


def only_removed_empty_derived_from(before: Any, after: Any, path: str = "") -> Optional[str]:
    """The invariant. Returns the path of the first unintended difference, or None when there is none.

    Key order is deliberately not compared: JSON objects are unordered, and the transform rebuilds
    them. Everything else must be identical, including every value the repair did not name.
    """
    if isinstance(before, dict):
        if not isinstance(after, dict):
            return path or "/"
        for name, value in before.items():
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name not in after:
                if not (name == DERIVED_FROM and value == ""):
                    return here
                continue
            difference = only_removed_empty_derived_from(value, after[name], here)
            if difference is not None:
                return difference
        for name in after:
            if name not in before:
                return f"{path}/{rest.json_pointer_component(name)}"
        return None
    if isinstance(before, list):
        if not isinstance(after, list) or len(before) != len(after):
            return path or "/"
        for index, value in enumerate(before):
            difference = only_removed_empty_derived_from(value, after[index], f"{path}/{index}")
            if difference is not None:
                return difference
        return None
    # Types are compared as well as values: Python equates False with 0 and True with 1, while JSON
    # keeps them apart, so equality alone would let one become the other unnoticed.
    return None if type(before) is type(after) and before == after else (path or "/")


STATIC_AT_TYPE = "https://schema.metadatacenter.org/core/StaticTemplateField"
MODEL_VERSION_KEY = "schema:schemaVersion"
ARTIFACT_VERSION_KEY = "pav:version"
# What a container's own title is composed from, by the same rule the artifact server applies on every
# ordinary write. A static field is a field here, as it is everywhere identifiers and titles are formed.
KIND_WORD = {
    "https://schema.metadatacenter.org/core/Template": "template",
    ELEMENT_AT_TYPE: "element",
    FIELD_AT_TYPE: "field",
    STATIC_AT_TYPE: "field",
}


def container_children(container: Any) -> Iterator[tuple[str, dict, bool]]:
    """The children a container declares, with their unwrapped definitions."""
    for name, child, multiple, error in rest.direct_schema_children(container):
        if not error and child is not None:
            yield name, child, multiple


def static_child_names(container: Any) -> set[str]:
    return {name for name, child, _multiple in container_children(container)
            if child.get(AT_TYPE) == STATIC_AT_TYPE}


def drop_static_field_demands(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Stop a container demanding a static field of its instances.

    A static field renders and holds nothing, so it is not a property of an instance and every CEDAR
    editor omits it. A container naming one in ``required``, in ``@context.required`` or in
    ``@context.properties`` describes an instance nothing will build, and no instance of it can
    validate. ``_ui.order`` and ``_ui.propertyLabels`` are where a static field belongs and are not
    touched.
    """
    changes: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        statics = static_child_names(result)
        if statics:
            for key, where in (("required", "required"),):
                names = result.get(key)
                if isinstance(names, list):
                    kept = [n for n in names if n not in statics]
                    for n in [n for n in names if n in statics]:
                        changes.append({"path": f"{path}/{key}", "replaced": n, "wrote": None,
                                        "where": where})
                    if kept != names:
                        result[key] = kept
            properties = result.get("properties")
            context = properties.get("@context") if isinstance(properties, dict) else None
            if isinstance(context, dict):
                names = context.get("required")
                if isinstance(names, list):
                    kept = [n for n in names if n not in statics]
                    for n in [n for n in names if n in statics]:
                        changes.append({"path": f"{path}/properties/@context/required",
                                        "replaced": n, "wrote": None, "where": "@context.required"})
                    if kept != names:
                        context["required"] = kept
                mapping = context.get("properties")
                if isinstance(mapping, dict):
                    for n in sorted(statics & set(mapping)):
                        changes.append({
                            "path": f"{path}/properties/@context/properties/"
                                    f"{rest.json_pointer_component(n)}",
                            "replaced": mapping[n], "wrote": None, "where": "@context.properties"})
                        del mapping[n]
        for name, child, multiple in container_children(container):
            declared = rest.child_path(path, name)
            here = f"{declared}/items" if multiple else declared
            repaired = walk(child, here)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_dropped_static_demands(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only differences remove a static child's name from where it was demanded.

    This walks containers the way the transform does rather than the document generically, because
    which names may disappear is decided by the container that declares them, and the three places
    they may be demanded all hang off that container.
    """

    def identical(old: Any, new: Any, path: str) -> Optional[str]:
        return None if type(old) is type(new) and old == new else (path or "/")

    def container(old: Any, new: Any, path: str) -> Optional[str]:
        if not isinstance(old, dict) or not isinstance(new, dict) or set(old) != set(new):
            return path or "/"
        statics = static_child_names(old)
        for name in old:
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == "required" and isinstance(old[name], list):
                if [n for n in old[name] if n not in statics] != new[name]:
                    return here
                continue
            if name == "properties" and isinstance(old[name], dict):
                difference = properties(old[name], new[name], statics, here)
                if difference is not None:
                    return difference
                continue
            difference = identical(old[name], new[name], here)
            if difference is not None:
                return difference
        return None

    def properties(old: dict, new: dict, statics: set[str], path: str) -> Optional[str]:
        if not isinstance(new, dict) or set(old) != set(new):
            return path
        children = {name for name, _child, _multiple in container_children({"properties": old})}
        for name in old:
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == "@context" and isinstance(old[name], dict):
                difference = context(old[name], new[name], statics, here)
                if difference is not None:
                    return difference
                continue
            if name in children:
                declared_old, declared_new = old[name], new[name]
                if declared_old.get("type") == "array":
                    if not isinstance(declared_new, dict) or set(declared_old) != set(declared_new):
                        return here
                    for key in declared_old:
                        inner = f"{here}/{rest.json_pointer_component(key)}"
                        difference = container(declared_old[key], declared_new[key], inner) \
                            if key == "items" else identical(declared_old[key], declared_new[key], inner)
                        if difference is not None:
                            return difference
                    continue
                difference = container(declared_old, declared_new, here)
                if difference is not None:
                    return difference
                continue
            difference = identical(old[name], new[name], here)
            if difference is not None:
                return difference
        return None

    def context(old: dict, new: dict, statics: set[str], path: str) -> Optional[str]:
        if not isinstance(new, dict) or set(old) != set(new):
            return path
        for name in old:
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == "required" and isinstance(old[name], list):
                if [n for n in old[name] if n not in statics] != new[name]:
                    return here
                continue
            if name == "properties" and isinstance(old[name], dict):
                if {k: v for k, v in old[name].items() if k not in statics} != new[name]:
                    return here
                continue
            difference = identical(old[name], new[name], here)
            if difference is not None:
                return difference
        return None

    return container(before, after, "")


INSTANCE_ROOT_MEMBERS = frozenset({
    "schema:isBasedOn", "schema:name", "schema:description", "pav:derivedFrom",
    "pav:createdOn", "pav:createdBy", "pav:lastUpdatedOn", "oslc:modifiedBy",
})


def drop_instance_demands_from_element(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Stop an element declaration demanding the members only an instance root carries.

    An element occurrence inside an instance carries ``@context``, ``@id`` and its own children.
    The provenance block and ``schema:isBasedOn`` belong to the instance itself, and no CEDAR editor
    has ever written them into an occurrence. A template whose element declaration lists them in
    ``required`` therefore describes an occurrence nothing builds, and every instance of it fails.
    The element meta-schema pins only the first two entries of that list, so such a template
    validates while none of its instances can.

    The template's own ``required`` is left alone: those members are exactly what an instance root
    must carry, and demanding them there is correct. Only an element's demands are narrowed, and
    only while ``@context`` and ``@id`` survive the narrowing, since the meta-schema requires both.
    """
    changes: list[dict[str, Any]] = []

    def narrow(element: Any, path: str) -> None:
        names = element.get("required")
        if not isinstance(names, list):
            return
        kept = [n for n in names if n not in INSTANCE_ROOT_MEMBERS]
        if kept == names:
            return
        if "@context" not in kept or "@id" not in kept:
            raise TransformRefused(
                f"{path or '/'} would keep neither @context nor @id, which the meta-schema requires")
        for dropped in [n for n in names if n in INSTANCE_ROOT_MEMBERS]:
            changes.append({"path": f"{path}/required", "replaced": dropped, "wrote": None})
        element["required"] = kept

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        for name, child, multiple in container_children(result):
            declared = rest.child_path(path, name)
            here = f"{declared}/items" if multiple else declared
            repaired = walk(child, here)
            if is_element(repaired):
                narrow(repaired, here)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_dropped_instance_demands(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only differences drop instance-root members from an element's ``required``.

    This walks containers the way the transform does. A name may leave a ``required`` list only where
    that list belongs to an element declaration, so the artifact's own demands are compared
    unchanged while an element's are compared against the narrowing.
    """

    def identical(old: Any, new: Any, path: str) -> Optional[str]:
        return None if type(old) is type(new) and old == new else (path or "/")

    def container(old: Any, new: Any, path: str, is_element_here: bool) -> Optional[str]:
        if not isinstance(old, dict) or not isinstance(new, dict) or set(old) != set(new):
            return path or "/"
        children = {name for name, _child, _multiple in container_children(old)}
        for name in old:
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == "required" and is_element_here and isinstance(old[name], list):
                if [n for n in old[name] if n not in INSTANCE_ROOT_MEMBERS] != new[name]:
                    return here
                continue
            if name == "properties" and isinstance(old[name], dict):
                difference = properties(old[name], new[name], children, here)
                if difference is not None:
                    return difference
                continue
            difference = identical(old[name], new[name], here)
            if difference is not None:
                return difference
        return None

    def properties(old: dict, new: dict, children: set[str], path: str) -> Optional[str]:
        if not isinstance(new, dict) or set(old) != set(new):
            return path
        for name in old:
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name not in children:
                difference = identical(old[name], new[name], here)
                if difference is not None:
                    return difference
                continue
            declared_old, declared_new = old[name], new[name]
            if isinstance(declared_old, dict) and isinstance(declared_old.get("items"), dict):
                if not isinstance(declared_new, dict) or set(declared_old) != set(declared_new):
                    return here
                for key in declared_old:
                    inner = f"{here}/{rest.json_pointer_component(key)}"
                    difference = (container(declared_old[key], declared_new[key], inner,
                                            is_element(declared_old[key]))
                                  if key == "items"
                                  else identical(declared_old[key], declared_new[key], inner))
                    if difference is not None:
                        return difference
                continue
            difference = container(declared_old, declared_new, here, is_element(declared_old))
            if difference is not None:
                return difference
        return None

    return container(before, after, "", False)

def mapped_serializing_children(container: Any) -> set[str]:
    """Children a container maps to a usable property IRI and whose values an instance carries.

    A non-serializing child, a section break or rich text say, is never a key of an instance, so it is
    not something the instance's ``@context`` can be made to declare.
    """
    mapping = context_properties(container)
    if not isinstance(mapping, dict):
        return set()
    names: set[str] = set()
    for name, child, _multiple in container_children(container):
        ui = child.get("_ui")
        if not isinstance(ui, dict) or ui.get("inputType") in rest.NON_SERIALIZING_INPUT_TYPES:
            continue
        present, value = mapped_property_iri(mapping.get(name))
        if present and rest.is_absolute_iri(value):
            names.add(name)
    return names


def complete_context_required(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """List in ``@context.required`` every child the container already maps to a property IRI.

    The two lists answer different questions. ``@context.properties`` says what an instance's context
    entry for a child must equal if it carries one; ``@context.required`` says it must carry one at
    all. A child in the first and not the second leaves the instance free to omit the entry, and an
    instance that omits it says nothing about what the field means, however well its value validates.

    Nothing is minted here: a child with no mapping stays unmapped and unrequired, because inventing a
    property IRI is a separate decision. Only names the container already maps are added, so the
    change tightens the contract to what the template itself already states.

    Where a container states no ``required`` at all the list is created, which is what an ordinary
    update does: the server synchronizes the two lists whenever ``@context`` is an object and its
    ``required`` is either absent or an array. A ``required`` that is present and is not an array is
    left alone, since the server refuses that shape rather than repairing it.
    """
    changes: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        mapped = mapped_serializing_children(result)
        properties = result.get("properties")
        context = properties.get("@context") if isinstance(properties, dict) else None
        stated = context.get("required") if isinstance(context, dict) else None
        if mapped and isinstance(context, dict) and (stated is None or isinstance(stated, list)):
            base = stated if isinstance(stated, list) else []
            listed = [entry for entry in base if isinstance(entry, str)]
            omitted = [name for name in
                       (n for n, _child, _multiple in container_children(result)) if
                       name in mapped and name not in listed]
            if omitted:
                context["required"] = list(base) + omitted
                for name in omitted:
                    changes.append({"path": f"{path}/properties/@context/required",
                                    "replaced": None, "wrote": name})
        for name, child, multiple in container_children(container):
            declared = rest.child_path(path, name)
            here = f"{declared}/items" if multiple else declared
            repaired = walk(child, here)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_completed_context_required(before: Any, after: Any) -> Optional[str]:
    """The invariant: a required list only gained names the container already maps, appended at the end."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            mapped = mapped_serializing_children(old)
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == "properties" and isinstance(old[name], dict):
                    difference = properties_walk(old[name], new[name], mapped, here)
                    if difference is not None:
                        return difference
                    continue
                if type(old[name]) is not type(new[name]) or old[name] != new[name]:
                    return here
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    def properties_walk(old: dict, new: dict, mapped: set[str], path: str) -> Optional[str]:
        if not isinstance(new, dict) or set(old) != set(new):
            return path
        children = {name for name, _child, _multiple in container_children({"properties": old})}
        for name in old:
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == "@context" and isinstance(old[name], dict):
                difference = context_walk(old[name], new[name], mapped, here)
                if difference is not None:
                    return difference
                continue
            if name in children:
                declared_old, declared_new = old[name], new[name]
                if isinstance(declared_old, dict) and declared_old.get("type") == "array":
                    if not isinstance(declared_new, dict) or set(declared_old) != set(declared_new):
                        return here
                    for key in declared_old:
                        inner = f"{here}/{rest.json_pointer_component(key)}"
                        difference = walk(declared_old[key], declared_new[key], inner) if key == "items" \
                            else (None if declared_old[key] == declared_new[key] else inner)
                        if difference is not None:
                            return difference
                    continue
                difference = walk(declared_old, declared_new, here)
                if difference is not None:
                    return difference
                continue
            if type(old[name]) is not type(new[name]) or old[name] != new[name]:
                return here
        return None

    def context_walk(old: dict, new: dict, mapped: set[str], path: str) -> Optional[str]:
        # The list may be created where none was stated, so it is the one key allowed to appear.
        if not isinstance(new, dict) or set(old) | {"required"} != set(new) | {"required"}:
            return path
        for name in set(old) | set(new):
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == "required":
                stated = old.get(name)
                if stated is not None and not isinstance(stated, list):
                    if new.get(name) != stated:
                        return here
                    continue
                base = stated if isinstance(stated, list) else []
                if not isinstance(new.get(name), list):
                    return here
                kept, appended = new[name][:len(base)], new[name][len(base):]
                if kept != base:
                    return here
                if any(entry not in mapped or entry in base for entry in appended):
                    return here
                if name not in old and not appended:
                    return here
                continue
            if (name in old) != (name in new):
                return here
            if type(old[name]) is not type(new[name]) or old[name] != new[name]:
                return here
        return None

    return walk(before, after, "")


CHILD_CONTAINER_TYPES = ("https://schema.metadatacenter.org/core/Template", ELEMENT_AT_TYPE)


def instance_carried_children(container: Any) -> list[str]:
    """The children an instance of a container carries under their own names, in presentation order.

    A static field holds nothing, and an attribute-value field's values sit under names an instance
    chooses, so neither is listed. The order is ``_ui.order``'s, which is how the Java writer lists
    children, with any child the order leaves out after it in declaration order.
    """
    names = [name for name, child, _multiple in container_children(container)
             if child.get(AT_TYPE) != STATIC_AT_TYPE
             and (child.get("_ui") or {}).get("inputType") != "attribute-value"]
    ui = container.get("_ui") if isinstance(container, dict) else None
    order = ui.get("order") if isinstance(ui, dict) and isinstance(ui.get("order"), list) else []
    ordered = [name for name in order if name in names]
    return list(dict.fromkeys(ordered + names))


def complete_child_required(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """List in a container's ``required`` every child an instance carries, as both libraries write it.

    A template or element written before that rule can leave some children out, and the strict
    TypeScript reader refuses it although the Java reader reads it. Adding the names is what any save
    through either library does, and it means every instance must then carry each child, so an
    instance missing one becomes invalid. Check every dependent instance against the candidate before
    writing a template.

    Names are appended after the ones already listed, which keep their order. A ``required`` that is
    absent or not an array is left alone, since every writer states one and its absence is a
    different defect.
    """
    changes: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict) or container.get(AT_TYPE) not in CHILD_CONTAINER_TYPES:
            return container
        result = copy.deepcopy(container)
        stated = result.get("required")
        if isinstance(stated, list):
            omitted = [name for name in instance_carried_children(result) if name not in stated]
            if omitted:
                result["required"] = list(stated) + omitted
                changes.extend({"path": f"{path}/required", "replaced": None, "wrote": name}
                               for name in omitted)
        for name, child, multiple in container_children(container):
            if not is_element(child):
                continue
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_completed_child_required(before: Any, after: Any) -> Optional[str]:
    """The invariant: each changed ``required`` only gained, at its end, children an instance carries."""
    for path, old, new in differences(before, after):
        if not path.endswith("/required") or not isinstance(old, list) or not isinstance(new, list):
            return path or "/"
        container = value_at(before, path[:-len("/required")])
        if not isinstance(container, dict) or container.get(AT_TYPE) not in CHILD_CONTAINER_TYPES:
            return path
        appended = new[len(old):]
        carried = instance_carried_children(container)
        if (new[:len(old)] != old or not appended or len(set(appended)) != len(appended)
                or any(name not in carried or name in old for name in appended)):
            return path
    return None


def inherently_multiple(field: Any) -> bool:
    """Whether a field takes several answers because of what it is, not because an author said so.

    A checkbox and an attribute-value field always do; a list does when its constraints say
    multiple choice. Shared by the repairs that turn on that rule, so they cannot come to
    different answers about the same field.
    """
    ui = field.get("_ui") if isinstance(field, dict) else None
    if not isinstance(ui, dict):
        return False
    if ui.get("inputType") in {"checkbox", "attribute-value"}:
        return True
    constraints = field.get("_valueConstraints")
    return ui.get("inputType") == "list" and isinstance(constraints, dict) \
        and constraints.get("multipleChoice") is True


def wrap_inherently_multiple(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Deploy an inherently multiple child as the array it always serializes to.

    Checkbox, attribute-value and multiple-choice list fields emit arrays whenever they are deployed,
    so a container describing one as an object rejects every populated instance of itself. The field's
    own metadata stays on the inner definition and cardinality moves to the array envelope, which is
    the same repair the patch tool makes. A standalone field artifact is excluded: it is the reusable
    inner definition and is correctly object-shaped, so only children under a container are examined.
    """
    changes: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        for name, child, multiple in container_children(container):
            declared = rest.child_path(path, name)
            here = f"{declared}/items" if multiple else declared
            repaired = walk(child, here)
            if multiple:
                result["properties"][name]["items"] = repaired
                continue
            if not inherently_multiple(repaired):
                result["properties"][name] = repaired
                continue
            stored = result["properties"][name]
            minimum = stored.get("minItems")
            if not isinstance(minimum, int) or isinstance(minimum, bool):
                # The bound both model libraries read for a child that is multiple by nature.
                minimum = 0
            maximum = stored.get("maxItems")
            bounded = maximum if isinstance(maximum, int) and not isinstance(maximum, bool) \
                and maximum > 0 else None
            if bounded is not None and bounded < minimum:
                raise TransformRefused(
                    f"{name!r} is object-shaped and its bounds contradict each other "
                    f"(maxItems {bounded} below minItems {minimum}); the cardinality needs a decision")
            inner = copy.deepcopy(repaired)
            inner.pop("minItems", None)
            inner.pop("maxItems", None)
            envelope: dict[str, Any] = {"type": "array", "minItems": minimum, "items": inner}
            if bounded is not None:
                envelope["maxItems"] = bounded
            result["properties"][name] = envelope
            changes.append({"path": declared, "replaced": "object", "wrote": "array",
                            "inputType": repaired.get("_ui", {}).get("inputType"),
                            "minItems": minimum, "maxItems": bounded})
        return result

    return walk(copy.deepcopy(artifact), ""), changes


ARRAY_JSON_TYPE = "array"
STRING_JSON_TYPE = "string"


def value_property_json_type(field: Any) -> Any:
    """The JSON type a field gives its ``@value`` property, or None where it gives none.

    Distinct from :func:`declared_value_type` below, which answers the datatype an instance value
    must state in ``@type``.
    """
    properties = field.get("properties") if isinstance(field, dict) else None
    declared = properties.get("@value") if isinstance(properties, dict) else None
    return declared.get("type") if isinstance(declared, dict) else None


def value_type_naming_array(declared: Any) -> bool:
    return declared == ARRAY_JSON_TYPE or (isinstance(declared, list) and ARRAY_JSON_TYPE in declared)


def value_type_without_array(declared: Any) -> Any:
    """The same declaration with the array replaced by the string a single answer is."""
    if declared == ARRAY_JSON_TYPE:
        return STRING_JSON_TYPE
    return [STRING_JSON_TYPE if entry == ARRAY_JSON_TYPE else entry for entry in declared]


def narrow_multi_select_value(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Type one answer of a multi-select as the string it is, not as another array.

    A field that takes several answers is deployed as an array of occurrences, and each occurrence
    holds one of them. Typing the occupant's own ``@value`` as an array as well says each answer is
    itself a list, which the model cannot represent: a literal field's ``@value`` is a string, and
    the several answers are the several occurrences. No editor produces that shape, so every
    populated instance of such a field is invalid against its own template while the template passes
    the meta-schema, which constrains neither side against the other.

    Only a child already deployed as an array and already multiple by nature is touched. A field
    holding an array while deployed as a single object is a different question - whether it should
    become multi-instance - and is left to :func:`wrap_inherently_multiple` and to a decision.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        for name, child, multiple in container_children(container):
            declared = rest.child_path(path, name)
            here = f"{declared}/items" if multiple else declared
            repaired = walk(child, here)
            if multiple and inherently_multiple(repaired):
                stored = value_property_json_type(repaired)
                if value_type_naming_array(stored):
                    narrowed = value_type_without_array(stored)
                    repaired = copy.deepcopy(repaired)
                    repaired["properties"]["@value"]["type"] = narrowed
                    changes.append({"path": f"{here}/properties/@value/type",
                                    "replaced": stored, "wrote": narrowed,
                                    "inputType": (repaired.get(UI_KEY) or {}).get(INPUT_TYPE_KEY)})
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(artifact, ""), changes


def decoded_constraint_iri(stored: Any) -> Optional[str]:
    """The IRI a percent-encoded constraint address means, where decoding once yields one.

    Decoding is the whole derivation, and it is checked rather than trusted: the result has to be
    an absolute IRI and has to re-encode to what was stored, so a value that merely contains a
    percent sign is left alone. Decoded once only - a value needing two passes was encoded twice
    and is a different accident.
    """
    if not isinstance(stored, str) or "%" not in stored or rest.is_absolute_iri(stored):
        return None
    decoded = urllib.parse.unquote(stored)
    if decoded == stored or not rest.is_absolute_iri(decoded):
        return None
    return decoded if urllib.parse.quote(decoded, safe="") == stored else None


def decode_constraint_iri(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a constraint's address as the IRI it is, not as an escaped copy of one.

    A constraint entry's ``uri`` addresses the ontology, branch, class or value set it names, and a
    terminology lookup resolves it directly. A percent-encoded one resolves to nothing: it reaches
    the server as a literal and matches no term, so the field offers an author no values at all.
    The meta-schema asks for a string with ``format: uri``, which an escaped IRI satisfies as a
    relative reference, so nothing refused it on write.

    Only inside a constraint entry, and only where decoding produces an absolute IRI that
    re-encodes to exactly what was stored. Everything else is left alone: a ``uri`` elsewhere in the
    document is not this repair's business, and a value that decoding does not account for needs a
    reading rather than a rule.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {}
        for name, value in node.items():
            here = f"{path}/{rest.json_pointer_component(name)}"
            decoded = decoded_constraint_iri(value) if name == "uri" and in_constraint_entry(path) \
                else None
            if decoded is not None:
                result[name] = decoded
                changes.append({"path": here, "replaced": value, "wrote": decoded})
            else:
                result[name] = walk(value, here)
        return result

    return walk(artifact, ""), changes


def only_decoded_constraint_iri(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is an escaped address becoming the IRI it re-encodes from."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == "uri" and new[name] != old[name]:
                    if not in_constraint_entry(path) or new[name] != decoded_constraint_iri(old[name]):
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


REQUIRED_KEY = "required"
STATIC_FIELD_AT_TYPE = "https://schema.metadatacenter.org/core/StaticTemplateField"
FIELD_AT_TYPES = frozenset({"https://schema.metadatacenter.org/core/TemplateField",
                            STATIC_FIELD_AT_TYPE})
TERM_CONSTRAINT_GROUPS = ("ontologies", "branches", "classes", "valueSets")
# A numeric or temporal field pins its datatype in the instance's `@type`, so both libraries
# demand it alongside the value. Every other literal field demands the value alone.
TYPED_LITERAL_INPUT_TYPES = frozenset({"numeric", "temporal"})


def canonical_required(definition: Any) -> tuple[Optional[list[str]], str]:
    """What both libraries write in a field's ``required``, and the shape that decided it.

    A field carries a value of one of two shapes, and the shape settles most of the question:

    - a literal field declares ``@value``, and both libraries demand it. A numeric or temporal
      field demands ``@type`` with it, because that is where the instance carries its datatype
    - an IRI field - a link, an external identifier, or a term drawn from a vocabulary - declares
      ``@id``, and both libraries emit no ``required`` at all

    The declared properties are what say which of the two, and nothing else does. ``_ui.inputType``
    cannot: a controlled-term field and a plain text field both render as ``textfield``, and only
    their value constraints tell them apart. It is consulted only for the datatype question, where
    ``numeric`` and ``temporal`` are input types of their own.

    A static field carries no value at all - it is a heading, an image, a block of prose - and
    neither library gives one a ``required`` whatever it declares. Production holds static fields
    whose ``properties`` accumulated artifact-level keys, so the shape is taken from the kind here
    rather than read off what such a field happens to declare.
    """
    if not isinstance(definition, dict):
        return None, ""
    at_type = definition.get(AT_TYPE)
    if not isinstance(at_type, str) or at_type not in FIELD_AT_TYPES:
        return None, ""
    if at_type == STATIC_FIELD_AT_TYPE:
        return None, "static"
    properties = definition.get("properties")
    if not isinstance(properties, dict):
        return None, ""
    literal, iri = AT_VALUE in properties, AT_ID in properties
    if literal == iri:  # neither shape, or both: nothing here says which was meant
        return None, ""
    if not literal:
        return None, "IRI"
    ui = definition.get("_ui")
    input_type = ui.get("inputType") if isinstance(ui, dict) else None
    if input_type in TYPED_LITERAL_INPUT_TYPES:
        return [AT_VALUE, AT_TYPE], "typed literal"
    return [AT_VALUE], "literal"


def canonicalise_iri_field_required(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove legacy IRI-field required lists, as the Java model renders them.

    This only relaxes JSON Schema presence requirements. It does not change the field's
    properties, entered values, vocabulary constraints or requiredValue authoring constraint.
    Select targets only after checking their Java-rendered counterparts have the same IRI
    value shape and no required list; a literal/IRI disagreement is a separate repair.
    """
    changes = []
    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(value, f"{path}/{index}") for index, value in enumerate(node)]
        if not isinstance(node, dict):
            return node
        wanted, shape = canonical_required(node)
        result = {}
        for name, value in node.items():
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == REQUIRED_KEY and shape == "IRI" and isinstance(value, list) and value:
                changes.append({"path": here, "replaced": value, "wrote": None})
            else:
                result[name] = walk(value, here)
        return result
    return walk(artifact, ""), changes


def only_canonicalised_iri_field_required(before: Any, after: Any) -> Optional[str]:
    """Every difference must remove a required list from an unambiguous IRI field."""
    for path, old, new in differences(before, after):
        if not path.endswith("/required") or new is not ABSENT or not isinstance(old, list) or not old:
            return path or "/"
        parent = value_at(before, path.rsplit("/", 1)[0])
        if not isinstance(parent, dict):
            return path
        kind = parent.get(AT_TYPE)
        properties = parent.get("properties")
        if not isinstance(kind, str) or kind not in FIELD_AT_TYPES or kind == STATIC_FIELD_AT_TYPE \
                or not isinstance(properties, dict) or AT_ID not in properties or AT_VALUE in properties:
            return path
    return None


def term_constrained(definition: Any) -> bool:
    """Whether the field draws its value from a vocabulary, which only an IRI field can."""
    constraints = definition.get("_valueConstraints") if isinstance(definition, dict) else None
    if not isinstance(constraints, dict):
        return False
    return any(constraints.get(group) for group in TERM_CONSTRAINT_GROUPS)


def noncanonical_context_demands(container: Any) -> set[str]:
    """Only orphan child names and attribute-group names; preserve namespace requirements."""
    if not isinstance(container, dict):
        return set()
    children = {name: child for name, child, _ in container_children(container)}
    required = container.get('properties', {}).get('@context', {}).get('required', [])
    namespaces = {'xsd', 'rdfs', 'pav', 'schema', 'oslc', 'skos', 'bibo'}
    return {name for name in required if isinstance(name, str) and not name.startswith('@')
            and ':' not in name and name not in namespaces
            and (name not in children or children[name].get('_ui', {}).get('inputType') == 'attribute-value')}


def drop_noncanonical_context_demands(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Relax context requirements for absent children and attribute-value groups.

    Apply only to targets compared with the Java-rendered schema. Keep all mappings and
    instance values; only the obligation to repeat these mappings is removed.
    """
    changes = []
    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(value, f'{path}/{index}') for index, value in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {key: walk(value, f'{path}/{rest.json_pointer_component(key)}') for key, value in node.items()}
        kind = node.get('@type')
        if isinstance(kind, str) and kind in {'https://schema.metadatacenter.org/core/Template', rest.TEMPLATE_ELEMENT}:
            removed = noncanonical_context_demands(node)
            if removed:
                old = node['properties']['@context']['required']
                new = [name for name in old if name not in removed]
                result['properties']['@context']['required'] = new
                changes.append({'path': path + '/properties/@context/required', 'replaced': old, 'wrote': new})
        return result
    return walk(artifact, ''), changes


def only_dropped_noncanonical_context_demands(before: Any, after: Any) -> Optional[str]:
    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or '/'
            for key in old:
                here = f'{path}/{rest.json_pointer_component(key)}'
                if here.endswith('/properties/@context/required'):
                    parent_path = here[:-len('/properties/@context/required')]
                    parent = before if not parent_path else value_at(before, parent_path)
                    kind = parent.get('@type') if isinstance(parent, dict) else None
                    removable = noncanonical_context_demands(parent) if isinstance(kind, str) and kind in {'https://schema.metadatacenter.org/core/Template', rest.TEMPLATE_ELEMENT} else set()
                    if not isinstance(old[key], list) or new[key] != [name for name in old[key] if name not in removable]:
                        return here
                else:
                    fault = walk(old[key], new[key], here)
                    if fault is not None:return fault
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):return path
            for index, value in enumerate(old):
                fault = walk(value, new[index], f'{path}/{index}')
                if fault is not None:return fault
            return None
        return None if json_equal(old, new) else path or '/'
    return walk(before, after, '')


def unfillable(demanded: Any, properties: Any) -> bool:
    """Whether a ``required`` names a property the field does not declare.

    This is the defect, and the whole of it. A field whose demands are all declared is satisfiable,
    whatever else it differs from the libraries in, and is none of this repair's business: writing
    the canonical list there could *add* a demand - a temporal field storing ``["@value"]`` where
    the libraries write ``["@value", "@type"]`` - and invalidate instances that validate today.
    """
    if not isinstance(demanded, list) or not isinstance(properties, dict):
        return False
    return any(key not in properties for key in demanded)


def canonicalise_field_required(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give a field the ``required`` its declared shape calls for.

    Production holds fields demanding a property they do not declare: an IRI field demanding
    ``@value``, and a literal field demanding ``@id``. No instance of either can validate. The
    demanded property is one the field gives an author no way to fill, and the field also sets
    ``additionalProperties: false``, so the value an author does supply is refused in turn. The
    field is unfillable in both directions rather than merely strict.

    Only a field demanding something it does not declare is touched, and it then takes the list the
    libraries write for its shape. That drops a demand on ``rdfs:label`` where one was made, since
    neither library emits it and it rides along with the impossible one. Every such case relaxes:
    nothing that validates today stops doing so, because nothing carrying that field validates
    today, and instances that could not validate at all may now.

    A field whose demands it does declare is left exactly as it stands, even where the libraries
    would write something else. Writing the canonical list there could add a demand rather than
    remove one, and that is a different change with a different risk.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        wanted, shape = canonical_required(node)
        stored = node.get(REQUIRED_KEY)
        settled = (shape and isinstance(stored, list) and stored != wanted
                   and unfillable(stored, node.get("properties")))
        result = {}
        if settled and wanted is not None and REQUIRED_KEY not in node:
            raise TransformRefused(f"{path}: cannot place `required` in a field that has none")
        for name, value in node.items():
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == REQUIRED_KEY and settled:
                changes.append({"path": here, "replaced": list(value), "wrote": wanted,
                                "shape": shape, "termConstrained": term_constrained(node)})
                if wanted is not None:
                    result[name] = list(wanted)
                continue
            result[name] = walk(value, here)
        return result

    return walk(artifact, ""), changes


def only_canonicalised_field_required(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is a field's ``required`` taking the value its shape calls for."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            if set(new) - set(old):
                return path or "/"
            wanted, shape = canonical_required(old)
            # The transform only ever touches a `required` naming something the field does not
            # declare, so the invariant holds a change to any other one to be someone else's.
            settled = shape and unfillable(old.get(REQUIRED_KEY), old.get("properties"))
            gone = set(old) - set(new)
            if gone and not (gone == {REQUIRED_KEY} and settled and wanted is None):
                return f"{path}/{rest.json_pointer_component(sorted(gone)[0])}"
            for name in new:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == REQUIRED_KEY and new[name] != old[name]:
                    if not settled or new[name] != wanted:
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def missing_literal_required(definition: Any) -> Optional[list[str]]:
    """The ``required`` a literal field should state when it states none, or ``None``.

    Both libraries give every literal field a ``required`` naming ``@value``, with ``@type`` for a
    numeric or temporal field, and both restore it when they read a field that lacks it, so no reader
    or writer notices the absence. A validator does: without the list, an instance of the field may
    omit its value altogether. Production holds tens of thousands of such fields, written by bulk
    generators that left the list out.

    Only an unambiguously literal field qualifies. It declares ``@value`` and not ``@id``, draws on no
    vocabulary, and has an input type that holds a literal. Its stored list must also be absent or
    empty, so a list that already demands something is never replaced. Adding the list tightens what
    an instance must carry, so a template takes it only when every dependent instance still validates.
    """
    wanted, shape = canonical_required(definition)
    if shape not in ("literal", "typed literal") or term_constrained(definition):
        return None
    ui = definition.get("_ui")
    input_type = ui.get("inputType") if isinstance(ui, dict) else None
    if not isinstance(input_type, str) or input_type in IRI_FIELD_INPUT_TYPES \
            or input_type == "attribute-value":
        return None
    return list(wanted) if definition.get(REQUIRED_KEY, []) == [] else None


def complete_literal_required(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give every literal field whose ``required`` is absent or empty the list both libraries write.

    The list is placed after ``description``, where the libraries write it, so a repaired field reads
    like a freshly rendered one.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    for path, node in schema_context_nodes(result):
        wanted = missing_literal_required(node)
        if wanted is None:
            continue
        changes.append({"path": path + "/" + REQUIRED_KEY, "replaced": node.get(REQUIRED_KEY), "wrote": wanted})
        keys = list(node)
        node[REQUIRED_KEY] = wanted
        if "description" in keys:
            for key in keys[keys.index("description") + 1:]:
                if key != REQUIRED_KEY:
                    node[key] = node.pop(key)
    return result, changes


def only_completed_literal_required(before: Any, after: Any) -> Optional[str]:
    """Every difference must be a literal field gaining the ``required`` its shape calls for."""
    allowed = {}
    for path, node in schema_context_nodes(before):
        wanted = missing_literal_required(node)
        if wanted is not None:
            allowed[path + "/" + REQUIRED_KEY] = wanted
    for path, old, new in differences(before, after):
        if path not in allowed or new != allowed[path] or not (old is ABSENT or old == []):
            return path or "/"
    return None


# What a literal field's `required` may name besides its value and still be settled: the slot that
# goes, and the label, which neither library demands of a literal.
SETTLEABLE_LITERAL_DEMANDS = frozenset({AT_ID, "rdfs:label"})


def settled_literal_required(definition: Any) -> Optional[list[str]]:
    """What a literal field declaring an unused ``@id`` slot should require once the slot goes.

    A field that declares both ``@value`` and ``@id`` lets an instance hold either, so nothing in
    the field says which it is for. When the field draws on no vocabulary and its instances hold only
    ``@value``, the ``@id`` slot is a leftover of whatever generated the field, and the field is the
    literal one both libraries write. Its ``required`` is then kept where it already demands the
    value, and otherwise, where it names nothing but ``@id`` and ``rdfs:label``, replaced by the list
    the libraries write. A list demanding both the value and ``@id`` would name the slot that goes,
    and any other list demands something this repair has no view on, so neither field qualifies.
    ``None`` means the field is not one to settle. Only a dependent-instance check establishes what
    the instances hold, so a template takes this repair only when every instance still validates.
    """
    if not isinstance(definition, dict) or definition.get(AT_TYPE) != FIELD_AT_TYPE:
        return None
    properties = definition.get("properties")
    ui = definition.get("_ui")
    input_type = ui.get("inputType") if isinstance(ui, dict) else None
    if not (isinstance(properties, dict) and AT_VALUE in properties and AT_ID in properties
            and not term_constrained(definition) and isinstance(input_type, str)
            and input_type not in IRI_FIELD_INPUT_TYPES and input_type != "attribute-value"):
        return None
    required = definition.get(REQUIRED_KEY, [])
    if not isinstance(required, list):
        return None
    if AT_VALUE in required:
        return None if AT_ID in required else list(required)
    if not set(required) <= SETTLEABLE_LITERAL_DEMANDS:
        return None
    literal = {key: value for key, value in definition.items() if key != REQUIRED_KEY}
    literal["properties"] = {key: value for key, value in properties.items() if key != AT_ID}
    return missing_literal_required(literal)


def settle_literal_value_slot(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Drop the unused ``@id`` slot from such a field and state the ``required`` it calls for."""
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    for path, node in schema_context_nodes(result):
        wanted = settled_literal_required(node)
        if wanted is None:
            continue
        removed = node["properties"].pop(AT_ID)
        changes.append({"path": path + "/properties/" + AT_ID, "replaced": removed, "wrote": None})
        stored = node.get(REQUIRED_KEY)
        if stored == wanted:
            continue
        changes.append({"path": path + "/" + REQUIRED_KEY, "replaced": stored, "wrote": wanted})
        keys = list(node)
        node[REQUIRED_KEY] = wanted
        if REQUIRED_KEY not in keys and "description" in keys:
            for key in keys[keys.index("description") + 1:]:
                node[key] = node.pop(key)
    return result, changes


def only_settled_literal_value_slot(before: Any, after: Any) -> Optional[str]:
    """Every difference must be such a field losing its ``@id`` slot or taking its ``required``."""
    removed, required = set(), {}
    for path, node in schema_context_nodes(before):
        wanted = settled_literal_required(node)
        if wanted is not None:
            removed.add(path + "/properties/" + AT_ID)
            required[path + "/" + REQUIRED_KEY] = wanted
    for path, old, new in differences(before, after):
        if path in removed and new is ABSENT:
            continue
        if path in required and new == required[path]:
            continue
        # A same-length list that changed is reported entry by entry, under the list's own path.
        parent = path.rsplit("/", 1)[0]
        if parent in required and value_at(after, parent) == required[parent]:
            continue
        return path or "/"
    return None


JSON_LD_ID = "@id"
EMPTY_IRI_ERROR = r"^(?:\[read\] )?An empty string is not a URI"


def drop_empty_instance_iri(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Take an empty ``@id`` out of a field that holds no IRI.

    An IRI-valued field - a link, an ORCID, a controlled term - says what it holds with ``@id``. A
    field nobody filled in holds no IRI, and the way to say that is to leave the key out: the
    occurrence is then an ordinary node with nothing in it. An empty string is not a way to say it.
    It is not an IRI, JSON-LD gives it no meaning, and ``cedar-artifact-library`` refuses to read
    one, so an instance carrying it has no YAML representation and answers 500 when asked for one.

    Nothing rejected it on write. The field's rendered schema types ``@id`` as a string with
    ``format: uri``, and an empty string satisfies that, so the validator holds these instances
    valid while the library will not read them. That gap is why the repair is worth making and why
    tightening the schema is a separate question: it would touch every stored template.

    ``null`` would also be read, and the library's own message offers it, but a node object's
    ``@id`` is defined to be a string and null is not one. Removal says the same thing in the shape
    an unfilled IRI field already has.

    The instance's own ``@id`` is left alone. An artifact whose identity is an empty string is a
    different defect and not one to settle by deleting its identity.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    stored_root = artifact.get(JSON_LD_ID)
    if isinstance(stored_root, str) and stored_root.strip() == "":
        raise TransformRefused("the instance's own @id is empty, which is a different defect")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        stored = node.get(JSON_LD_ID)
        empty = path != "" and isinstance(stored, str) and stored.strip() == ""
        result = {}
        for name, value in node.items():
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == JSON_LD_ID and empty:
                changes.append({"path": here, "replaced": stored, "wrote": None})
                continue
            result[name] = walk(value, here)
        return result

    return walk(artifact, ""), changes


def only_dropped_empty_instance_iri(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only keys gone are empty ``@id``s below the root."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            if set(new) - set(old):
                return path or "/"
            gone = set(old) - set(new)
            unexpected = sorted(gone - {JSON_LD_ID})
            if unexpected:
                return f"{path}/{rest.json_pointer_component(unexpected[0])}"
            if gone:
                stored = old[JSON_LD_ID]
                if path == "" or not isinstance(stored, str) or stored.strip() != "":
                    return f"{path}/{JSON_LD_ID}"
            for name in new:
                difference = walk(old[name], new[name], f"{path}/{rest.json_pointer_component(name)}")
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


TITLE_KEY = "title"
SCHEMA_NAME_KEY = "schema:name"
ARTIFACT_NOUN = {
    "https://schema.metadatacenter.org/core/Template": "template",
    "https://schema.metadatacenter.org/core/TemplateElement": "element",
    "https://schema.metadatacenter.org/core/TemplateField": "field",
    "https://schema.metadatacenter.org/core/StaticTemplateField": "field",
}


def composed_title(definition: Any) -> Optional[str]:
    """The title a definition of this name and kind has, or None where it does not have one."""
    if not isinstance(definition, dict):
        return None
    # `@type` is a string on an artifact and a JSON Schema fragment inside `properties`, so ask
    # only where it is the former.
    at_type = definition.get(AT_TYPE)
    noun = ARTIFACT_NOUN.get(at_type) if isinstance(at_type, str) else None
    name = definition.get(SCHEMA_NAME_KEY)
    if noun is None or not isinstance(name, str) or not name:
        return None
    return f"{name} {noun} schema"


def compose_artifact_title(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write the title an artifact's name and kind compose, where it holds another.

    ``title`` names the JSON Schema constraining instances of an artifact, and it restates the
    artifact's own name: an artifact called Study has a template schema called "Study template
    schema" and there is nothing else it could be called. It carries nothing an author decided, so
    a stored one that differs is not an alternative anybody chose.

    An older editor composed it from a lowercased name, so the stored title disagrees with the name
    beside it in case alone - "Template with Text Field 1" against "Template with text field 1
    template schema". Both model libraries derive the title on read, so such an artifact is
    rewritten the moment anything reads and writes it; composing it here means the stored document
    says what every reader of it already says.

    Every nested definition carries its own, so the walk covers them with the root.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {}
        wanted = composed_title(node)
        for name, value in node.items():
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == TITLE_KEY and wanted is not None and isinstance(value, str) and value != wanted:
                result[name] = wanted
                changes.append({"path": here, "replaced": value, "wrote": wanted})
            else:
                result[name] = walk(value, here)
        return result

    return walk(artifact, ""), changes


def only_composed_artifact_title(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is a title becoming the one its own name and kind compose."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == TITLE_KEY and new[name] != old[name]:
                    if new[name] != composed_title(old):
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


ACRONYM_KEY = "acronym"
# The three keys that together address a constraint's vocabulary. A paste into the acronym lands in
# all of them, so a repair reaching only one leaves an address still pointing at a browse page.
SOURCE_KEYS = ("acronym", "name", "uri")
# Confirmed addresses, {storedValue: {acronym, name, uri}}, from `acronym_sheet.py`. Empty unless
# --acronyms names a file, and a value absent from it is reported rather than guessed at.
ACRONYMS: dict[str, dict[str, str]] = {}
CONSTRAINT_GROUPS = ("ontologies", "valueSets", "classes", "branches")


def in_constraint_entry(path: str) -> bool:
    return any(f"/{group}/" in f"{path}/" for group in CONSTRAINT_GROUPS)


def resolve_constraint_source(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write the address a constraint's vocabulary is reached by, where one was confirmed.

    An `acronym`, a `name` and a `uri` together say which vocabulary serves a constraint's terms.
    Production holds a pasted BioPortal browse URL in all three of an entry, which addresses
    nothing: the acronym carries a query string, the uri points at a page rather than an ontology,
    and the name repeats the paste. The meta-schema asks only for strings, so nothing refused it.

    Nothing is derived here. `acronym_sheet.py` proposes an address for each stored value and checks
    every part against BioPortal, and only what an owner confirmed reaches this transform, keyed by
    the value the entry holds. A key holding something other than that value is left alone, so a
    good name beside a bad acronym survives; a value the sheet does not carry is reported. An
    acronym that addresses the wrong vocabulary is worse than one that addresses none, because a
    lookup then succeeds against the wrong terms and nothing says so.

    The entry's kind is not touched. Whether an entry that names a whole ontology was meant to name
    one class within it is a question about intent, which no lookup answers.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    if not ACRONYMS:
        raise TransformRefused("no confirmed addresses supplied; pass --acronyms")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        stored = node.get(ACRONYM_KEY)
        confirmed = ACRONYMS.get(stored) if isinstance(stored, str) else None
        if confirmed is None or not in_constraint_entry(path):
            return {name: walk(value, f"{path}/{rest.json_pointer_component(name)}")
                    for name, value in node.items()}
        # Only a value the sheet saw and named is overwritten. The acronym and the uri hold
        # different spellings of the same paste - the uri keeps the browse prefix - so the sheet
        # records each exactly rather than the transform matching a shape.
        replaceable = set(confirmed.get("replaces") or [stored])
        result = {}
        for name, value in node.items():
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name in SOURCE_KEYS and value in replaceable and name in confirmed:
                result[name] = confirmed[name]
                changes.append({"path": here, "replaced": value, "wrote": confirmed[name]})
            else:
                result[name] = walk(value, here)
        return result

    return walk(artifact, ""), changes


def only_resolved_constraint_source(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is a key that held the corrupted value taking its confirmed one."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            stored = old.get(ACRONYM_KEY)
            confirmed = ACRONYMS.get(stored) if isinstance(stored, str) else None
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if new[name] != old[name] and name in SOURCE_KEYS:
                    replaceable = set(confirmed.get("replaces") or [stored]) if confirmed else set()
                    if (confirmed is None or not in_constraint_entry(path)
                            or old[name] not in replaceable
                            or new[name] != confirmed.get(name)):
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


# Confirmed narrowings, {artifactId: {entryPath: branchEntry}}, from a planner. Empty unless
# --branches names a file; the path identifies one entry, because a template holds several and only
# the named one is meant to move.
BRANCHES: dict[str, dict[str, dict[str, Any]]] = {}
BRANCH_REQUIRED = ("source", "acronym", "name", "uri", "maxDepth")


def node_at(artifact: Any, path: str) -> Any:
    node = artifact
    for step in [p for p in path.split("/") if p]:
        step = step.replace("~1", "/").replace("~0", "~")
        if isinstance(node, list):
            if not step.isdigit() or int(step) >= len(node):
                return None
            node = node[int(step)]
        elif isinstance(node, dict):
            if step not in node:
                return None
            node = node[step]
        else:
            return None
    return node


def narrow_ontology_constraint_to_branch(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Constrain a field to the branch its author meant, not to every term the ontology serves.

    An `ontologies` entry admits any term in a vocabulary; a `branches` entry admits one subtree.
    Where a field was meant to offer a single branch and ended up naming the whole ontology, every
    instance of it may say more than the template intended, and nothing reports that because both
    shapes are valid.

    Which entry moves, and to which branch, is named per artifact and per path rather than derived:
    a template holds several `ontologies` entries and only the named one is meant to move. The
    branch entry is supplied whole and written as given, so what an owner confirmed is what is
    stored, and it must carry every key the meta-schema requires of a branch.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    planned = BRANCHES.get(artifact.get("@id"))
    if not planned:
        return artifact, []
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    # Every path names an entry of the stored body, so the entries leave each list together: one
    # removed first would move the others, and a second path would then name a different entry.
    leaving: dict[str, set[int]] = {}
    for path, branch in planned.items():
        missing = [k for k in BRANCH_REQUIRED if k not in branch]
        if missing:
            raise TransformRefused(f"the branch named for {path} states no {', '.join(missing)}")
        constraints_path, _, index = path.rpartition("/ontologies/")
        if not constraints_path or not index.isdigit():
            raise TransformRefused(f"{path} does not name an ontologies entry")
        constraints = node_at(result, constraints_path)
        if not isinstance(constraints, dict) or not isinstance(constraints.get("ontologies"), list):
            raise TransformRefused(f"no ontologies list at {constraints_path}")
        if int(index) >= len(constraints["ontologies"]):
            raise TransformRefused(f"no entry {index} at {constraints_path}/ontologies")
        leaving.setdefault(constraints_path, set()).add(int(index))
        constraints.setdefault("branches", []).append(dict(branch))
        changes.append({"path": path, "replaced": constraints["ontologies"][int(index)], "wrote": dict(branch)})
    for constraints_path, indices in leaving.items():
        constraints = node_at(result, constraints_path)
        constraints["ontologies"] = [entry for position, entry in enumerate(constraints["ontologies"])
                                     if position not in indices]
    return result, changes


def only_narrowed_ontology_constraint(before: Any, after: Any) -> Optional[str]:
    """The invariant: each named entry left `ontologies`, its confirmed branch arrived, and nothing else
    changed.

    Stated from the confirmed plan and the two documents, without the transform: a run applies the
    invariant to the transform's own output, so one that re-ran the transform could never fail. A run
    that moved a different entry, wrote a branch nobody confirmed or touched anything else is caught.
    """
    planned = BRANCHES.get(before.get("@id")) if isinstance(before, dict) else None
    expected: dict[str, tuple[set[int], list[dict[str, Any]]]] = {}
    for path, branch in (planned or {}).items():
        constraints_path, _, index = path.rpartition("/ontologies/")
        if not constraints_path or not index.isdigit():
            return path
        leaving, arriving = expected.setdefault(constraints_path, (set(), []))
        leaving.add(int(index))
        arriving.append(dict(branch))
    for constraints_path, (leaving, arriving) in expected.items():
        was, now = node_at(before, constraints_path), node_at(after, constraints_path)
        if not isinstance(was, dict) or not isinstance(now, dict) \
                or not isinstance(was.get("ontologies"), list) \
                or any(index >= len(was["ontologies"]) for index in leaving):
            return constraints_path
        kept = [entry for index, entry in enumerate(was["ontologies"]) if index not in leaving]
        if not json_equal(now.get("ontologies"), kept):
            return constraints_path + "/ontologies"
        prior = was.get("branches", [])
        if not isinstance(prior, list) or not json_equal(now.get("branches"), prior + arriving):
            return constraints_path + "/branches"
    for pointer, _was, _now in differences(before, after):
        if not any(pointer == stem or pointer.startswith(stem + "/")
                   for constraints_path in expected
                   for stem in (constraints_path + "/ontologies", constraints_path + "/branches")):
            return pointer
    return None


PREVIOUS_VERSION_KEY = "pav:previousVersion"


def drop_unusable_previous_version(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Stop an artifact naming a predecessor by something that is not one.

    ``pav:previousVersion`` points at the artifact this one succeeds, so its value is that
    artifact's IRI. Production holds version strings there - one of them the artifact's own version,
    which would have it succeed itself. Neither addresses an artifact, and the meta-schema asks only
    for a string, so nothing refused them on write.

    Removal, because nothing says what was meant. A version string names no artifact, and where the
    artifact carries no ``pav:derivedFrom`` either there is no predecessor to recover; a first
    version has none to name in the first place. No meta-schema requires the key, so an artifact
    without it is saying the truth rather than losing a fact. A value that is an absolute IRI is
    left alone whether or not it resolves, because that is a different question and a different
    repair.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    stored = artifact.get(PREVIOUS_VERSION_KEY)
    if not isinstance(stored, str) or rest.is_absolute_iri(stored):
        return artifact, []
    result = {k: v for k, v in artifact.items() if k != PREVIOUS_VERSION_KEY}
    return result, [{"path": f"/{rest.json_pointer_component(PREVIOUS_VERSION_KEY)}",
                     "replaced": stored, "wrote": None}]


def only_dropped_unusable_previous_version(before: Any, after: Any) -> Optional[str]:
    """The invariant: the one key that left held a value that was not an absolute IRI."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "/"
    gone = set(before) - set(after)
    if set(after) - set(before):
        return "/"
    # Name the removal that is not allowed, rather than whichever sorts first, so the report says
    # what is wrong with the candidate.
    unexpected = sorted(gone - {PREVIOUS_VERSION_KEY})
    if unexpected:
        return f"/{rest.json_pointer_component(unexpected[0])}"
    if gone:
        stored = before[PREVIOUS_VERSION_KEY]
        if not isinstance(stored, str) or rest.is_absolute_iri(stored):
            return f"/{PREVIOUS_VERSION_KEY}"
    for key in after:
        if after[key] != before[key]:
            return f"/{rest.json_pointer_component(key)}"
    return None


UNIT_OF_MEASURE_KEY = "unitOfMeasure"


def blank_unit(constraints: Any) -> bool:
    """Whether this ``_valueConstraints`` states a unit that states nothing."""
    if not isinstance(constraints, dict) or UNIT_OF_MEASURE_KEY not in constraints:
        return False
    stored = constraints[UNIT_OF_MEASURE_KEY]
    return isinstance(stored, str) and stored.strip() == ""


def drop_blank_unit_of_measure(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Stop a field stating a unit of measure that names no unit.

    ``unitOfMeasure`` says what a number is measured in. An empty string names nothing, so it says
    exactly what leaving the key out says, and the two are not worth distinguishing: a reader
    showing the unit beside the value has nothing to show either way. The meta-schema asks only for
    a string, so nothing refused it on write.

    Removal rather than repair, because there is no unit to recover. A field whose unit is a string
    with anything in it is left alone, whitespace included after trimming - inventing a unit for a
    number would put in the document something nobody measured.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {}
        for name, value in node.items():
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == VALUE_CONSTRAINTS_KEY and blank_unit(value):
                trimmed = {k: v for k, v in value.items() if k != UNIT_OF_MEASURE_KEY}
                changes.append({"path": f"{here}/{UNIT_OF_MEASURE_KEY}",
                                "replaced": value[UNIT_OF_MEASURE_KEY], "wrote": None})
                result[name] = walk(trimmed, here)
            else:
                result[name] = walk(value, here)
        return result

    return walk(artifact, ""), changes


def only_dropped_blank_unit_of_measure(before: Any, after: Any) -> Optional[str]:
    """The invariant: every difference is a blank unit leaving, and nothing else moves."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            gone = set(old) - set(new)
            if set(new) - set(old):
                return path or "/"
            if gone and not (gone == {UNIT_OF_MEASURE_KEY} and path.endswith("/" + VALUE_CONSTRAINTS_KEY)
                             and isinstance(old[UNIT_OF_MEASURE_KEY], str)
                             and old[UNIT_OF_MEASURE_KEY].strip() == ""):
                return f"{path}/{sorted(gone)[0]}"
            for name in new:
                difference = walk(old[name], new[name], f"{path}/{rest.json_pointer_component(name)}")
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def only_narrowed_multi_select_value(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is one multi-select answer's type, re-derived rather than trusted.

    The narrowed declaration is recomputed from the stored one, so a transform that wrote some other
    type, or touched a field that is not multiple by nature, is caught here rather than written.
    """

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if (name == "type" and path.endswith("/properties/@value")
                        and new[name] != old[name]):
                    if not value_type_naming_array(old[name]) \
                            or new[name] != value_type_without_array(old[name]):
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def only_wrapped_inherently_multiple(before: Any, after: Any) -> Optional[str]:
    """The invariant: a child became an array envelope around exactly its former self.

    The inner definition must be the stored one with its cardinality keys lifted out, and nothing
    else in the document may differ.
    """

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            for name in set(old) | set(new):
                here = f"{path}/{rest.json_pointer_component(name)}"
                if (name in old) != (name in new):
                    return here
                wrapped = isinstance(old[name], dict) and isinstance(new[name], dict) \
                    and old[name].get("type") != "array" and new[name].get("type") == "array"
                if wrapped:
                    difference = envelope_difference(old[name], new[name], here)
                    if difference is not None:
                        return difference
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    def envelope_difference(stored: dict, envelope: dict, path: str) -> Optional[str]:
        if set(envelope) - {"type", "minItems", "maxItems", "items"}:
            return path
        inner = envelope.get("items")
        expected = {k: v for k, v in stored.items() if k not in ("minItems", "maxItems")}
        if inner != expected:
            return f"{path}/items"
        if not isinstance(envelope.get("minItems"), int):
            return f"{path}/minItems"
        if "maxItems" in envelope and not isinstance(envelope["maxItems"], int):
            return f"{path}/maxItems"
        return None

    return walk(before, after, "")


def stamp_model_version(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write the current model version on every definition that already conforms to it.

    ``schema:schemaVersion`` asserts that the definition carrying it conforms to the model it names, so
    stamping one onto a definition that does not replaces a detectable defect with an undetectable one.
    This writes only over a version that parses; the tool validates every body before it is written,
    which is what makes the assertion true rather than hopeful.

    A template states a version on each nested field and element as well as at its root, and the two
    drift apart, so the walk covers both. A version that is absent or does not parse is left where it
    stands: inferring which model a definition was authored against is a different decision from moving
    one that is merely behind, and the inventory goes on reporting the ones left alone. Refusing the
    artifact outright is reserved for the case where that is all there is to do, which keeps a refusal
    visible in the record instead of reporting an artifact nothing touched as though it were clean.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []
    unsettled: list[tuple[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        here = f"{path}/{rest.json_pointer_component(MODEL_VERSION_KEY)}"
        stored = definition.get(MODEL_VERSION_KEY)
        required = audit.model_version_for(definition)
        if stored != required:
            if isinstance(stored, str) and audit.VERSION_PATTERN.match(stored):
                result[MODEL_VERSION_KEY] = required
                changes.append({"path": here, "replaced": stored, "wrote": required})
            else:
                unsettled.append((here, stored))
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    stamped = walk(copy.deepcopy(artifact), "")
    if not changes and unsettled:
        path, stored = unsettled[0]
        raise TransformRefused(
            f"{path} is {stored!r}, which does not parse as a version; an absent or malformed version "
            "is a different decision from a stale one")
    return stamped, changes


def only_stamped_model_version(before: Any, after: Any) -> Optional[str]:
    """The invariant: model versions moved to the current one or stood still, and nothing else moved."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == MODEL_VERSION_KEY:
                    if new[name] == old[name]:
                        continue
                    moved_to_current = new[name] == audit.model_version_for(old)
                    came_from_a_version = isinstance(old[name], str) \
                        and bool(audit.VERSION_PATTERN.match(old[name]))
                    if not (moved_to_current and came_from_a_version):
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


DRAFT_STATUS = "bibo:draft"
STATUS_KEY = "bibo:status"


# What `cedar-artifact-library` assigns a freshly created artifact: Version.DEFAULT.
DEFAULT_ARTIFACT_VERSION = "0.0.1"


def unreadable_version(value: Any) -> bool:
    """Whether a stated version says nothing any rule can turn into a version.

    Not merely unparseable: a short numeric value is completed by padding and a prerelease tag is
    dropped by settling, each of which derives its answer from what is written. This is what is
    left — a string that carries no version at all.
    """
    return (isinstance(value, str) and not audit.VERSION_PATTERN.match(value)
            and rest.padded_version(value) is None and rest.release_version(value) is None)


VALUE_CONSTRAINTS_KEY = "_valueConstraints"
CLASSES_KEY = "classes"


LITERALS_KEY = "literals"


UI_KEY = "_ui"
INPUT_TYPE_KEY = "inputType"
LIST_INPUT_TYPE = "list"
MULTIPLE_CHOICE_KEY = "multipleChoice"


# Where an artifact says nothing about its own making, what it says about its last change is the
# only evidence left. Each derivation is recorded in the change so the substitution stays visible.
DERIVED_PROVENANCE = ((rest.CREATED_ON, rest.UPDATED_ON), (rest.CREATED_BY, rest.MODIFIED_BY))


def derive_absent_provenance(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Fill a null creation date or author from what the artifact records about its last change.

    The meta-schema requires both keys and lets both be null, so an artifact that says nothing
    about who made it or when is valid, and five standalone fields in production say exactly that
    while naming who last touched them.

    The date is a lower bound: an artifact created earlier than it records is understated, not
    misdescribed. The author is an inference and the weaker of the two — it asserts that the last
    person to touch the artifact is the one who made it, which is likely for a draft written once
    and never edited, and wrong if someone else edited it since. Both derivations are named in the
    change record rather than presented as recovered fact.

    A value already present is never overwritten, and a null with no counterpart to derive from is
    left alone: there is nothing to say.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            result = {name: walk(value, f"{path}/{rest.json_pointer_component(name)}")
                      for name, value in node.items()}
            for absent, source in DERIVED_PROVENANCE:
                if absent not in result or result[absent] is not None:
                    continue
                derived = result.get(source)
                if not isinstance(derived, str) or not derived:
                    continue
                result[absent] = derived
                changes.append({"path": f"{path}/{rest.json_pointer_component(absent)}",
                                "replaced": None, "wrote": derived, "derivedFrom": source})
            return result
        if isinstance(node, list):
            return [walk(value, f"{path}/{index}") for index, value in enumerate(node)]
        return node

    repaired = walk(copy.deepcopy(artifact), "")
    if artifact.get(STATUS_KEY) != DRAFT_STATUS:
        raise TransformRefused(
            f"provenance is only derived on a draft; this artifact is {artifact.get(STATUS_KEY)!r}")
    return repaired, changes


def only_derived_absent_provenance(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only changes are null provenance taking the value it was derived from."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            derived = dict(DERIVED_PROVENANCE)
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name in derived and new[name] != old[name]:
                    if old[name] is not None or new[name] != old.get(derived[name]):
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


CONTROLLED_TERM_INPUT_TYPE = "controlled-term"
TEXTFIELD_INPUT_TYPE = "textfield"
DEFAULT_VALUE_KEY = "defaultValue"


def name_a_controlled_term_field_as_it_is_modelled(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write ``controlled-term`` as the input type the model actually has.

    CEDAR has no ``controlled-term`` input type. A controlled term is a text field carrying term
    constraints — classes, branches, value sets or ontologies — so a field naming that type is
    describing itself with a word the model never defined, and no reader can take it: the artifact
    has no YAML representation at all.

    Only a field that carries at least one term constraint is renamed, because that is what makes
    ``textfield`` the same field said properly rather than a different field. One carrying none
    would become a plain text box, which is a change to what it collects and an author's to make.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []
    refusals: list[str] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            result = {name: walk(value, f"{path}/{rest.json_pointer_component(name)}")
                      for name, value in node.items()}
            ui = result.get(UI_KEY)
            if isinstance(ui, dict) and ui.get(INPUT_TYPE_KEY) == CONTROLLED_TERM_INPUT_TYPE:
                here = f"{path}/{rest.json_pointer_component(UI_KEY)}/{INPUT_TYPE_KEY}"
                constraints = result.get(VALUE_CONSTRAINTS_KEY)
                constraints = constraints if isinstance(constraints, dict) else {}
                terms = sum(len(constraints.get(k) or []) for k in rest.TERM_CONSTRAINT_KEYS)
                if not terms:
                    refusals.append(f"{here} names no term source, so a text field would collect "
                                    "something different")
                else:
                    result[UI_KEY] = {**ui, INPUT_TYPE_KEY: TEXTFIELD_INPUT_TYPE}
                    changes.append({"path": here, "replaced": CONTROLLED_TERM_INPUT_TYPE,
                                    "wrote": TEXTFIELD_INPUT_TYPE})
            return result
        if isinstance(node, list):
            return [walk(value, f"{path}/{index}") for index, value in enumerate(node)]
        return node

    repaired = walk(copy.deepcopy(artifact), "")
    if artifact.get(STATUS_KEY) != DRAFT_STATUS:
        raise TransformRefused(
            f"an input type is only rewritten on a draft; this artifact is {artifact.get(STATUS_KEY)!r}")
    if refusals:
        raise TransformRefused(refusals[0] + (f" ({len(refusals)} in all)" if len(refusals) > 1 else ""))
    return repaired, changes


def only_named_controlled_term_fields(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only change is controlled-term becoming textfield, where terms are named."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            oldUi, newUi = old.get(UI_KEY), new.get(UI_KEY)
            if (isinstance(oldUi, dict) and isinstance(newUi, dict)
                    and oldUi.get(INPUT_TYPE_KEY) != newUi.get(INPUT_TYPE_KEY)):
                here = f"{path}/{rest.json_pointer_component(UI_KEY)}/{INPUT_TYPE_KEY}"
                constraints = old.get(VALUE_CONSTRAINTS_KEY)
                constraints = constraints if isinstance(constraints, dict) else {}
                if (oldUi.get(INPUT_TYPE_KEY) != CONTROLLED_TERM_INPUT_TYPE
                        or newUi.get(INPUT_TYPE_KEY) != TEXTFIELD_INPUT_TYPE
                        or not sum(len(constraints.get(k) or []) for k in rest.TERM_CONSTRAINT_KEYS)):
                    return here
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == UI_KEY and isinstance(oldUi, dict) and isinstance(newUi, dict):
                    if set(oldUi) != set(newUi):
                        return here
                    for key in oldUi:
                        if key == INPUT_TYPE_KEY:
                            continue
                        difference = walk(oldUi[key], newUi[key],
                                          f"{here}/{rest.json_pointer_component(key)}")
                        if difference is not None:
                            return difference
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def drop_unresolvable_default(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove a default that points at a term the field offers no way to reach.

    A controlled-term default is ``{termUri, rdfs:label}``. On a field with no ontology, value set,
    class or branch, nothing can resolve it, and the library refuses to read the artifact at all
    because the field's kind and its default's kind disagree.

    The default goes rather than being rewritten as text: the author chose a term, and a label is
    what that term is called rather than the value they meant to store. A field that does name a
    term source is left alone, since there the default may well be legitimate.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            result = {name: walk(value, f"{path}/{rest.json_pointer_component(name)}")
                      for name, value in node.items()}
            constraints = result.get(VALUE_CONSTRAINTS_KEY)
            if isinstance(constraints, dict):
                default = constraints.get(DEFAULT_VALUE_KEY)
                terms = sum(len(constraints.get(k) or []) for k in rest.TERM_CONSTRAINT_KEYS)
                if (isinstance(default, dict) and not terms
                        and rest.CONTROLLED_TERM_DEFAULT_KEYS <= set(default)):
                    without = {k: v for k, v in constraints.items() if k != DEFAULT_VALUE_KEY}
                    result[VALUE_CONSTRAINTS_KEY] = without
                    changes.append({
                        "path": f"{path}/{rest.json_pointer_component(VALUE_CONSTRAINTS_KEY)}"
                                f"/{DEFAULT_VALUE_KEY}",
                        "replaced": default.get("rdfs:label"), "wrote": None})
            return result
        if isinstance(node, list):
            return [walk(value, f"{path}/{index}") for index, value in enumerate(node)]
        return node

    repaired = walk(copy.deepcopy(artifact), "")
    if artifact.get(STATUS_KEY) != DRAFT_STATUS:
        raise TransformRefused(
            f"a default is only dropped on a draft; this artifact is {artifact.get(STATUS_KEY)!r}")
    return repaired, changes


def only_dropped_unresolvable_defaults(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only change is an unreachable term default being removed."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            removed = set(old) - set(new)
            if set(new) - set(old):
                return path or "/"
            if removed:
                if removed != {DEFAULT_VALUE_KEY}:
                    return path or "/"
                default = old.get(DEFAULT_VALUE_KEY)
                terms = sum(len(old.get(k) or []) for k in rest.TERM_CONSTRAINT_KEYS)
                if (not isinstance(default, dict) or terms
                        or not rest.CONTROLLED_TERM_DEFAULT_KEYS <= set(default)):
                    return f"{path}/{DEFAULT_VALUE_KEY}"
            for name in old:
                if name in removed:
                    continue
                difference = walk(old[name], new[name], f"{path}/{rest.json_pointer_component(name)}")
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


TEMPORAL_INPUT_TYPE = "temporal"
GRANULARITY_KEY = "temporalGranularity"
TEMPORAL_TYPE_KEY = "temporalType"
# What the Template Editor's own settings panel writes for a plain date, and what 23 of the 26
# configured temporal fields in production carry.
DEFAULT_GRANULARITY = "day"
DEFAULT_TEMPORAL_TYPE = "xsd:date"


def state_temporal_precision(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Say what precision a temporal field is read at, where it says nothing.

    A date with no ``temporalGranularity`` and no ``temporalType`` cannot be read by
    ``cedar-artifact-library`` at all, so the artifact has no YAML representation. The editor wrote
    the pair only when an author opened the field's settings, and the meta-schema never asked for
    it, so a date added and saved reached the store without one.

    Day precision on an ``xsd:date`` is what the editor itself picks for a plain date, so this
    states what the field would have carried had its settings been opened. A field that already
    states either half is left alone: a partial statement is an author's, and completing it would
    mean deciding which half is right.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            result = {}
            for name, value in node.items():
                result[name] = walk(value, f"{path}/{rest.json_pointer_component(name)}")
            ui = result.get(UI_KEY)
            if isinstance(ui, dict) and ui.get(INPUT_TYPE_KEY) == TEMPORAL_INPUT_TYPE:
                constraints = result.get(VALUE_CONSTRAINTS_KEY)
                constraints = constraints if isinstance(constraints, dict) else None
                states_granularity = isinstance(ui.get(GRANULARITY_KEY), str)
                states_type = isinstance((constraints or {}).get(TEMPORAL_TYPE_KEY), str)
                if constraints is not None and not states_granularity and not states_type:
                    result[UI_KEY] = {**ui, GRANULARITY_KEY: DEFAULT_GRANULARITY}
                    result[VALUE_CONSTRAINTS_KEY] = {**constraints,
                                                     TEMPORAL_TYPE_KEY: DEFAULT_TEMPORAL_TYPE}
                    changes.append({"path": f"{path}/{rest.json_pointer_component(UI_KEY)}/{GRANULARITY_KEY}",
                                    "replaced": None, "wrote": DEFAULT_GRANULARITY})
                    changes.append({"path": f"{path}/{rest.json_pointer_component(VALUE_CONSTRAINTS_KEY)}"
                                            f"/{TEMPORAL_TYPE_KEY}",
                                    "replaced": None, "wrote": DEFAULT_TEMPORAL_TYPE})
            return result
        if isinstance(node, list):
            return [walk(value, f"{path}/{index}") for index, value in enumerate(node)]
        return node

    repaired = walk(copy.deepcopy(artifact), "")
    if artifact.get(STATUS_KEY) != DRAFT_STATUS:
        raise TransformRefused(
            f"a field's precision is only stated on a draft; this artifact is "
            f"{artifact.get(STATUS_KEY)!r}")
    return repaired, changes


def only_stated_temporal_precision(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only changes are the two keys a temporal field was missing."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            added = set(new) - set(old)
            if set(old) - set(new) or added:
                # Only the two keys may appear, and only inside the nodes that hold them.
                if added - {GRANULARITY_KEY, TEMPORAL_TYPE_KEY} or set(old) - set(new):
                    return path or "/"
                if GRANULARITY_KEY in added and (
                        old.get(INPUT_TYPE_KEY) != TEMPORAL_INPUT_TYPE
                        or new[GRANULARITY_KEY] != DEFAULT_GRANULARITY):
                    return f"{path}/{GRANULARITY_KEY}"
                if TEMPORAL_TYPE_KEY in added and new[TEMPORAL_TYPE_KEY] != DEFAULT_TEMPORAL_TYPE:
                    return f"{path}/{TEMPORAL_TYPE_KEY}"
            for name in old:
                difference = walk(old[name], new[name], f"{path}/{rest.json_pointer_component(name)}")
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def present_choices_as_a_list(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Make a field that lists permitted values the kind of field that offers them.

    ``_valueConstraints.literals`` is a closed set of choices. Only a radio, checkbox or list field
    presents one, so a text field carrying it describes a control it is not: the options are stored,
    and whether a reader sees them depends on which library reads the artifact. A single-select list
    is what the field already says it is in every other respect — a closed set, ``multipleChoice``
    already stated, the requirement already stated — so only the input type moves.

    Deliberately narrow. Radio is not offered, because choosing between a dropdown and a row of
    buttons is a presentation decision about how many options a reader can stand to see, and that is
    the author's rather than a repair's. A field whose ``multipleChoice`` is absent is refused for
    the same reason: the list would have to guess whether one answer is allowed or several.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []
    refusals: list[str] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            result = {}
            for name, value in node.items():
                result[name] = walk(value, f"{path}/{rest.json_pointer_component(name)}")
            ui = result.get(UI_KEY)
            constraints = result.get(VALUE_CONSTRAINTS_KEY)
            if isinstance(ui, dict) and isinstance(constraints, dict):
                literals = constraints.get(LITERALS_KEY)
                stated = ui.get(INPUT_TYPE_KEY)
                if (isinstance(literals, list) and literals
                        and stated not in rest.CHOICE_INPUT_TYPES):
                    here = f"{path}/{rest.json_pointer_component(UI_KEY)}/{INPUT_TYPE_KEY}"
                    if not isinstance(constraints.get(MULTIPLE_CHOICE_KEY), bool):
                        refusals.append(f"{here} states no multipleChoice, so how many answers "
                                        "a list would allow is a decision rather than a repair")
                    else:
                        result[UI_KEY] = {**ui, INPUT_TYPE_KEY: LIST_INPUT_TYPE}
                        changes.append({"path": here, "replaced": stated, "wrote": LIST_INPUT_TYPE})
            return result
        if isinstance(node, list):
            return [walk(value, f"{path}/{index}") for index, value in enumerate(node)]
        return node

    repaired = walk(copy.deepcopy(artifact), "")
    if artifact.get(STATUS_KEY) != DRAFT_STATUS:
        raise TransformRefused(
            f"a field's type is only changed on a draft; this artifact is {artifact.get(STATUS_KEY)!r}")
    if refusals:
        raise TransformRefused(refusals[0] + (f" ({len(refusals)} in all)" if len(refusals) > 1 else ""))
    return repaired, changes


def only_presented_choices_as_a_list(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only change is an input type becoming ``list``, on a field with options.

    Every option, the multiple-choice flag and the requirement are compared like any other value,
    so a repair that touched what the field offers rather than how it offers it is caught here.
    """

    def offered_choices(node: Any) -> bool:
        constraints = node.get(VALUE_CONSTRAINTS_KEY) if isinstance(node, dict) else None
        literals = constraints.get(LITERALS_KEY) if isinstance(constraints, dict) else None
        return isinstance(literals, list) and bool(literals)

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            # The input type is judged where the options are visible: a field, not its _ui alone.
            oldUi, newUi = old.get(UI_KEY), new.get(UI_KEY)
            if (isinstance(oldUi, dict) and isinstance(newUi, dict)
                    and oldUi.get(INPUT_TYPE_KEY) != newUi.get(INPUT_TYPE_KEY)):
                here = f"{path}/{rest.json_pointer_component(UI_KEY)}/{INPUT_TYPE_KEY}"
                if (newUi.get(INPUT_TYPE_KEY) != LIST_INPUT_TYPE
                        or oldUi.get(INPUT_TYPE_KEY) in rest.CHOICE_INPUT_TYPES
                        or not offered_choices(old)
                        or not isinstance((old.get(VALUE_CONSTRAINTS_KEY) or {}).get(MULTIPLE_CHOICE_KEY), bool)):
                    return here
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == UI_KEY and isinstance(oldUi, dict) and isinstance(newUi, dict):
                    if set(oldUi) != set(newUi):
                        return here
                    for key in oldUi:
                        if key == INPUT_TYPE_KEY:
                            continue
                        difference = walk(oldUi[key], newUi[key],
                                          f"{here}/{rest.json_pointer_component(key)}")
                        if difference is not None:
                            return difference
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")




def has_a_label(entry: Any) -> bool:
    """Whether a permitted value names itself."""
    return isinstance(entry, dict) and isinstance(entry.get("label"), str) and entry["label"] != ""


def drop_blank_literal(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove a permitted value that has no label.

    A literal's label is the value an instance stores, so a blank entry offers a choice whose
    answer cannot be told from no answer. What it is reaching for — that the field may be left
    alone — is already what ``requiredValue: false`` says, so removing the entry takes away a
    second, lossier way of saying it rather than taking away a choice.

    Refused where it would empty a list, since a list field with no permitted values is a
    different change, and on anything that is not a draft.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []
    refusals: list[str] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            result = {}
            for name, value in node.items():
                here = f"{path}/{rest.json_pointer_component(name)}"
                if (name == VALUE_CONSTRAINTS_KEY and isinstance(value, dict)
                        and isinstance(value.get(LITERALS_KEY), list)):
                    entries = value[LITERALS_KEY]
                    kept = [entry for entry in entries if has_a_label(entry)]
                    if len(kept) != len(entries):
                        literals_path = f"{here}/{LITERALS_KEY}"
                        if not kept:
                            refusals.append(f"{literals_path} would be left with no permitted value")
                        else:
                            for index, entry in enumerate(entries):
                                if not has_a_label(entry):
                                    changes.append({"path": f"{literals_path}/{index}",
                                                    "replaced": entry.get("label"), "wrote": None})
                            value = {**value, LITERALS_KEY: kept}
                result[name] = walk(value, here)
            return result
        if isinstance(node, list):
            return [walk(value, f"{path}/{index}") for index, value in enumerate(node)]
        return node

    repaired = walk(copy.deepcopy(artifact), "")
    if artifact.get(STATUS_KEY) != DRAFT_STATUS:
        raise TransformRefused(
            f"a permitted value is only dropped on a draft; this artifact is {artifact.get(STATUS_KEY)!r}")
    if refusals:
        raise TransformRefused(refusals[0] + (f" ({len(refusals)} in all)" if len(refusals) > 1 else ""))
    return repaired, changes


def only_dropped_blank_literals(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only change is unlabelled permitted values, removed in place."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if (name == LITERALS_KEY and isinstance(old[name], list)
                        and isinstance(new[name], list) and len(old[name]) != len(new[name])):
                    if new[name] != [e for e in old[name] if has_a_label(e)]:
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")




def resolves_to_a_term(entry: Any) -> bool:
    """Whether a class constraint points at anything."""
    return isinstance(entry, dict) and isinstance(entry.get("uri"), str) and entry["uri"] != ""


def drop_unresolved_class_constraint(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove a class constraint whose URI is the empty string.

    A class constraint is a pointer to a term, so one pointing at ``""`` offers a choice that
    cannot be resolved: both model libraries refuse to read it, which leaves the template with no
    YAML representation. The entry carries a label and nothing else, and no term exists to give it
    — the converter that wrote these had an empty ``conceptURI`` in its own input, meaning the
    harmonisation upstream had already concluded there was none.

    Removing the entry loses the fact that the label was once offered as a choice. That is the
    point of the repair rather than an oversight: what it offered was unusable, and the alternative
    readings — inventing a near-miss term, or leaving the template unreadable — are both worse.

    Refused where it would empty a list, since a controlled-term field left with no constraint at
    all is a different change, and on anything that is not a draft, since dropping a choice a
    published template offered is not a repair.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []
    refusals: list[str] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            result = {}
            for name, value in node.items():
                here = f"{path}/{rest.json_pointer_component(name)}"
                if (name == VALUE_CONSTRAINTS_KEY and isinstance(value, dict)
                        and isinstance(value.get(CLASSES_KEY), list)):
                    entries = value[CLASSES_KEY]
                    kept = [entry for entry in entries if resolves_to_a_term(entry)]
                    if len(kept) != len(entries):
                        classes_path = f"{here}/{CLASSES_KEY}"
                        if not kept:
                            refusals.append(f"{classes_path} would be left with no constraint at all")
                        elif node.get(STATUS_KEY) is not None and node.get(STATUS_KEY) != DRAFT_STATUS:
                            refusals.append(f"{classes_path} is on a {node.get(STATUS_KEY)!r} artifact")
                        else:
                            for index, entry in enumerate(entries):
                                if not resolves_to_a_term(entry):
                                    changes.append({
                                        "path": f"{classes_path}/{index}",
                                        "replaced": entry.get("prefLabel"), "wrote": None})
                            value = {**value, CLASSES_KEY: kept}
                result[name] = walk(value, here)
            return result
        if isinstance(node, list):
            return [walk(value, f"{path}/{index}") for index, value in enumerate(node)]
        return node

    repaired = walk(copy.deepcopy(artifact), "")
    if artifact.get(STATUS_KEY) != DRAFT_STATUS:
        raise TransformRefused(
            f"a class constraint is only dropped on a draft; this artifact is "
            f"{artifact.get(STATUS_KEY)!r}")
    if refusals:
        raise TransformRefused(refusals[0] + (f" ({len(refusals)} in all)" if len(refusals) > 1 else ""))
    return repaired, changes


def only_dropped_unresolved_class_constraints(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only change is class constraints pointing at nothing, removed in place.

    A list that shrank is checked against the filter itself, so the survivors have to be exactly
    the entries that resolve, in the order they were already in. Every other list must keep its
    length, and every other value must be identical.
    """

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if (name == CLASSES_KEY and isinstance(old[name], list)
                        and isinstance(new[name], list) and len(old[name]) != len(new[name])):
                    if new[name] != [e for e in old[name] if resolves_to_a_term(e)]:
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def default_unreadable_version(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give a draft whose stated version carries no version the one a new artifact gets.

    ``0.0.1`` is not a guess at what the author meant: nothing in ``requestJson`` or ``asd`` means
    anything, and the alternative to writing the default is leaving the artifact with no YAML
    representation for good. It is what the library would have assigned had the caller supplied
    nothing at all, which is the honest reading of a field that was filled by accident.

    Deliberately last of the three version repairs, and never a fallback for the other two: a value
    padding or settling can read is theirs, because those recover what was written rather than
    replacing it.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []
    published: list[str] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        stored = definition.get(ARTIFACT_VERSION_KEY)
        if unreadable_version(stored):
            here = f"{path}/{rest.json_pointer_component(ARTIFACT_VERSION_KEY)}"
            if definition.get(STATUS_KEY) != DRAFT_STATUS:
                published.append(f"{here} is {definition.get(STATUS_KEY)!r}")
            else:
                result[ARTIFACT_VERSION_KEY] = DEFAULT_ARTIFACT_VERSION
                changes.append({"path": here, "replaced": stored,
                                "wrote": DEFAULT_ARTIFACT_VERSION})
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    defaulted = walk(artifact, "")
    if published:
        raise TransformRefused(
            "a version is only defaulted on a draft, and " + published[0]
            + (f" ({len(published)} in all)" if len(published) > 1 else ""))
    return defaulted, changes


def only_defaulted_unreadable_version(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is an unreadable version on a draft becoming the default."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == ARTIFACT_VERSION_KEY and new[name] != old[name]:
                    if not unreadable_version(old[name]) or new[name] != DEFAULT_ARTIFACT_VERSION:
                        return here
                    if old.get(STATUS_KEY) != DRAFT_STATUS:
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")




def settle_prerelease_version(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a version carrying a prerelease tag as its release.

    ``1.0.0-rc1`` is correct semver whose tag the model's three integers cannot hold, so the
    artifact has no YAML representation until the tag goes. Dropping it is a reading of what was
    meant rather than a completion of what was written — unlike padding, something is discarded —
    so this is a separate repair an owner asks for, not one the tool applies on its own.

    Refused unless every definition carrying such a version is a draft. On a published artifact the
    version is what other things cite, and changing which release it claims is not a repair.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []
    published: list[str] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        stored = definition.get(ARTIFACT_VERSION_KEY)
        release = rest.release_version(stored) if isinstance(stored, str) else None
        if release is not None:
            here = f"{path}/{rest.json_pointer_component(ARTIFACT_VERSION_KEY)}"
            if definition.get(STATUS_KEY) != DRAFT_STATUS:
                published.append(f"{here} is {definition.get(STATUS_KEY)!r}")
            else:
                result[ARTIFACT_VERSION_KEY] = release
                changes.append({"path": here, "replaced": stored, "wrote": release})
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    settled = walk(artifact, "")
    if published:
        raise TransformRefused(
            "a prerelease version is only settled on a draft, and " + published[0]
            + (f" ({len(published)} in all)" if len(published) > 1 else ""))
    return settled, changes


def only_settled_prerelease_version(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is a prerelease version becoming its own release, nothing else.

    The release is re-derived from the stored value rather than trusted, and the status is compared
    like any other value, so a repair that moved a draft to published would be caught here.
    """

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == ARTIFACT_VERSION_KEY and new[name] != old[name]:
                    if not isinstance(old[name], str) or new[name] != rest.release_version(old[name]):
                        return here
                    if old.get(STATUS_KEY) != DRAFT_STATUS:
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def pad_artifact_version(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a short numeric ``pav:version`` as the three-part version it means.

    ``0.9`` is ``0.9.0`` and ``1`` is ``1.0.0``: the missing parts are zero, which is the only
    reading available and the one the library assumes the moment it can parse the value at all.
    Until it can, the artifact has no YAML representation — a JSON read returns the stored bytes
    unexamined while a YAML read transcodes them and fails — so this is what restores one.

    A version carrying a prerelease tag is left alone: ``1.0.0-rc1`` is correct semver that the
    model's three integers cannot hold, which is a limitation to decide about rather than a value
    to rewrite. So is anything a rule cannot read, such as ``asd``; inventing a version for it
    would replace a visible defect with an invisible one. Both go on being reported.

    A template states a version on each nested definition as well as at its root, and the two drift
    apart, so the walk covers both.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        stored = definition.get(ARTIFACT_VERSION_KEY)
        if isinstance(stored, str) and not audit.VERSION_PATTERN.match(stored):
            padded = rest.padded_version(stored)
            if padded is not None:
                result[ARTIFACT_VERSION_KEY] = padded
                changes.append({"path": f"{path}/{rest.json_pointer_component(ARTIFACT_VERSION_KEY)}",
                                "replaced": stored, "wrote": padded})
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(artifact, ""), changes


def only_padded_artifact_version(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is a short numeric version becoming the one it means.

    The padding has to be re-derived from the stored value rather than trusted, so a transform that
    wrote some other version would be caught here rather than shipped.
    """

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == ARTIFACT_VERSION_KEY and new[name] != old[name]:
                    if not isinstance(old[name], str) or new[name] != rest.padded_version(old[name]):
                        return here
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def stamp_static_field_model_version(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Declare the current model version on a static field that states none.

    A static field is a model specification like any other definition, and the model gives it a
    version. ``static-field-meta-schema.json`` omits the property, which is why an absence there is
    accepted on write while the library writes one on every render; the omission is a defect in the
    meta-schema rather than a decision, and this fills the artifacts ahead of closing it.

    Narrower than :func:`stamp_model_version` on purpose. That one moves a version that is merely
    behind and refuses to guess at one that is absent or unparseable, which is the right answer
    wherever the model already demands a version. Here the demand is the thing being added, so the
    absence is the defect. A static field stating a version, current or not, is left to the other
    repair, and nothing but a static field is touched.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        if definition.get("@type") == STATIC_AT_TYPE and MODEL_VERSION_KEY not in definition:
            result[MODEL_VERSION_KEY] = audit.MODEL_VERSION
            changes.append({"path": f"{path}/{rest.json_pointer_component(MODEL_VERSION_KEY)}",
                            "replaced": None, "wrote": audit.MODEL_VERSION})
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(artifact, ""), changes


def only_stamped_static_field_model_version(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only change is a static field gaining the current model version.

    An addition is what this repair makes, so unlike its sibling the walk has to admit one key
    appearing — and admit exactly that one, on exactly that kind of node, with exactly that value.
    Nothing may be removed and no other value may move.
    """

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            if set(old) - set(new):
                return path or "/"
            added = set(new) - set(old)
            if added - {MODEL_VERSION_KEY}:
                return path or "/"
            if added:
                here = f"{path}/{rest.json_pointer_component(MODEL_VERSION_KEY)}"
                if old.get("@type") != STATIC_AT_TYPE or new[MODEL_VERSION_KEY] != audit.MODEL_VERSION:
                    return here
            for name in old:
                difference = walk(old[name], new[name], f"{path}/{rest.json_pointer_component(name)}")
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def complete_ui_order(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Append to ``_ui.order`` the children a container declares but does not list.

    The order is a presentation index over the children, not the authority for whether one exists, so
    a child absent from it is invisible rather than gone. Each omitted key is appended after the
    existing order, which changes no established position. The inverse drift, an order entry naming no
    child, is deliberately left alone: the store does not hold enough to synthesize the child, and
    removing the entry would discard the only remaining evidence that it was there.
    """
    changes: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        names = [name for name, _child, _multiple in container_children(container)]
        ui = result.get("_ui")
        if names and isinstance(ui, dict) and isinstance(ui.get("order"), list):
            listed = [entry for entry in ui["order"] if isinstance(entry, str)]
            omitted = [name for name in names if name not in listed]
            if omitted:
                ui["order"] = list(ui["order"]) + omitted
                for name in omitted:
                    changes.append({"path": f"{path}/_ui/order", "replaced": None, "wrote": name})
        for name, child, multiple in container_children(container):
            declared = rest.child_path(path, name)
            here = f"{declared}/items" if multiple else declared
            repaired = walk(child, here)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def unusable_order_entries(container: Any) -> list[str]:
    """The entries of a container's ``_ui.order`` that name no child and never could.

    An order entry is a presentation index over the children, so one naming no child renders nothing
    and is inert. That alone does not make it safe to remove: where a child was deleted from
    ``properties`` and left in the order, the entry is the only surviving evidence that it existed, and
    discarding it costs more than the tidiness is worth. Two cases carry their own proof that nothing
    is lost.

    The first is an entry bearing a name the model reserves for an artifact's own keywords, which no
    child can ever be called; these arrive when a writer pours every key of an object into the order.
    The second is a name that a rename left behind, recognised by the container declaring a child whose
    name is the entry with each ``/`` replaced by ``-`` — the spelling a property name is allowed. The
    renamed child is present and already ordered, so the stale entry duplicates a record that survives
    in full.
    """
    ui = container.get("_ui") if isinstance(container, dict) else None
    order = ui.get("order") if isinstance(ui, dict) else None
    if not isinstance(order, list):
        return []
    declared = {name for name, _child, _multiple in container_children(container)}
    unusable = []
    for entry in order:
        if not isinstance(entry, str) or entry in declared:
            continue
        if entry in rest.RESERVED_CHILD_NAMES or ("/" in entry and entry.replace("/", "-") in declared):
            unusable.append(entry)
    return unusable


def drop_unusable_order_entries(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove the order entries that name no child and never could."""
    changes: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        unusable = unusable_order_entries(container)
        if unusable:
            ui = result["_ui"]
            ui["order"] = [entry for entry in ui["order"]
                           if not (isinstance(entry, str) and entry in unusable)]
            for entry in unusable:
                changes.append({"path": f"{path}/_ui/order", "replaced": entry, "wrote": None})
        for name, child, multiple in container_children(container):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_dropped_unusable_order_entries(before: Any, after: Any) -> Optional[str]:
    """The invariant: an order list lost only unusable entries, and kept the rest in sequence."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            unusable = unusable_order_entries(old)
            for name in old:
                here = f"{path}/{rest.json_pointer_component(name)}"
                if name == "_ui" and unusable and isinstance(old[name], dict) and isinstance(new[name], dict):
                    difference = ui_order_difference(old[name], new[name], unusable, here)
                    if difference is not None:
                        return difference
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    def ui_order_difference(old: dict, new: dict, unusable: list[str], path: str) -> Optional[str]:
        if set(old) != set(new):
            return path
        for name in old:
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name != "order":
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
                continue
            kept = [entry for entry in old[name]
                    if not (isinstance(entry, str) and entry in unusable)]
            if new[name] != kept:
                return here
        return None

    return walk(before, after, "")


def only_appended_ui_order(before: Any, after: Any) -> Optional[str]:
    """The invariant: an order list only gained declared children, appended after what it already held."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            declared = {name for name, _child, _multiple in container_children(old)}
            for name in set(old) | set(new):
                here = f"{path}/{rest.json_pointer_component(name)}"
                if (name in old) != (name in new):
                    return here
                if name == "_ui" and isinstance(old[name], dict) and isinstance(new[name], dict):
                    difference = ui_difference(old[name], new[name], declared, here)
                    if difference is not None:
                        return difference
                    continue
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    def ui_difference(old: dict, new: dict, declared: set[str], path: str) -> Optional[str]:
        for name in set(old) | set(new):
            here = f"{path}/{rest.json_pointer_component(name)}"
            if (name in old) != (name in new):
                return here
            if name == "order" and isinstance(old[name], list) and isinstance(new[name], list):
                kept, appended = new[name][:len(old[name])], new[name][len(old[name]):]
                if kept != old[name]:
                    return here
                if any(entry not in declared or entry in old[name] for entry in appended):
                    return here
                continue
            difference = walk(old[name], new[name], here)
            if difference is not None:
                return difference
        return None

    return walk(before, after, "")


def drop_zero_term_count(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Delete a ``numTerms`` written as zero, which claims a constraint matches nothing.

    ``numTerms`` caches how many terms a controlled-term constraint covers, so a reader can size a
    picker before asking the terminology server. Zero says the constraint matches nothing, which would
    make the field unfillable, and no constraint in production means that: the value is a sentinel for
    a count that was never taken. Deleting the key restores the honest state, an unknown count, which
    is what every reader already handles when the key is absent.
    """
    changes: list[dict[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        constraints = result.get("_valueConstraints")
        if isinstance(constraints, dict):
            for key in audit.COUNTED_CONSTRAINT_KEYS:
                entries = constraints.get(key)
                if not isinstance(entries, list):
                    continue
                for index, entry in enumerate(entries):
                    if not isinstance(entry, dict) or not audit.is_plain_int(entry.get("numTerms")):
                        continue
                    if entry["numTerms"] != 0:
                        continue
                    del entry["numTerms"]
                    changes.append({"path": f"{path}/_valueConstraints/{key}/{index}/numTerms",
                                    "replaced": 0, "wrote": None})
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_dropped_zero_term_counts(before: Any, after: Any) -> Optional[str]:
    """The invariant: only a ``numTerms`` of exactly zero went, and nothing else moved."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            for key in set(old) | set(new):
                here = f"{path}/{rest.json_pointer_component(key)}"
                if key not in new:
                    if key != "numTerms" or old[key] != 0 or not audit.is_plain_int(old[key]):
                        return here
                    continue
                if key not in old:
                    return here
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def drop_stray_cardinality_keys(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Delete ``minItems`` and ``maxItems`` from a child deployed as a single object.

    The two keys are JSON Schema's bounds on an array, and a child deployed as an object holds one
    value by construction. Left in place they read as a cardinality the deployment cannot express, and
    a reader that believes them describes a child that does not exist. Removing them changes nothing
    an instance may contain: the object deployment already permits exactly one value.
    """
    changes: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        for name, child, multiple in container_children(container):
            declared_path = rest.child_path(path, name)
            repaired = walk(child, f"{declared_path}/items" if multiple else declared_path)
            if multiple:
                result["properties"][name]["items"] = repaired
                continue
            # A child deployed as an object is its own declaration, so the bounds come off the
            # walked result rather than the original, which the walk would otherwise reinstate.
            for key in ("minItems", "maxItems"):
                if key in repaired:
                    changes.append({"path": f"{declared_path}/{key}",
                                    "replaced": repaired[key], "wrote": None})
                    del repaired[key]
            result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_dropped_stray_cardinality_keys(before: Any, after: Any) -> Optional[str]:
    """The invariant: bounds went only from a child that is not an array, and nothing else moved."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            single = {name for name, _child, multiple in container_children(old) if not multiple}
            declarations = old.get("properties") if isinstance(old.get("properties"), dict) else {}
            for key in set(old) | set(new):
                here = f"{path}/{rest.json_pointer_component(key)}"
                if (key in old) != (key in new):
                    return here
                if key == "properties" and isinstance(old[key], dict) and isinstance(new[key], dict):
                    difference = properties_difference(old[key], new[key], single, here)
                    if difference is not None:
                        return difference
                    continue
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    def properties_difference(old: dict, new: dict, single: set[str], path: str) -> Optional[str]:
        if set(old) != set(new):
            return path
        for name in old:
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name in single and isinstance(old[name], dict) and isinstance(new[name], dict):
                for key in set(old[name]) | set(new[name]):
                    there = f"{here}/{rest.json_pointer_component(key)}"
                    if key not in new[name]:
                        if key not in ("minItems", "maxItems"):
                            return there
                        continue
                    if key not in old[name]:
                        return there
                    difference = walk(old[name][key], new[name][key], there)
                    if difference is not None:
                        return difference
                continue
            difference = walk(old[name], new[name], here)
            if difference is not None:
                return difference
        return None

    return walk(before, after, "")


def settle_temporal_type(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write the temporal type a temporal field's own granularity already settles.

    ``_valueConstraints.temporalType`` is what makes a temporal field fillable; without it the field
    sits in the template as a slot nobody can complete. A granularity of a day or coarser can only be
    a date, so the field itself already says what it holds and the type is read off rather than
    chosen. Below a day the field may hold a time of day or a full timestamp, the granularity does not
    decide between them, and those fields are left for the stored values to settle.
    """
    changes: list[dict[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        ui = definition.get("_ui")
        constraints = definition.get("_valueConstraints")
        settled = audit.GRANULARITY_TO_TEMPORAL_TYPE.get(
            ui.get("temporalGranularity")) if isinstance(ui, dict) else None
        if isinstance(ui, dict) and ui.get("inputType") == "temporal" and settled is not None \
                and isinstance(constraints, dict) and not constraints.get("temporalType"):
            result["_valueConstraints"]["temporalType"] = settled
            changes.append({"path": f"{path}/_valueConstraints/temporalType",
                            "replaced": constraints.get("temporalType"), "wrote": settled})
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_settled_temporal_types(before: Any, after: Any) -> Optional[str]:
    """The invariant: a temporal type appeared only where the field's own granularity settles it.

    The granularity sits in ``_ui`` and the type in ``_valueConstraints``, so the two are read
    together at the definition that holds both rather than at the block that changed.
    """

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            ui = old.get("_ui")
            settled = audit.GRANULARITY_TO_TEMPORAL_TYPE.get(
                ui.get("temporalGranularity")) if isinstance(ui, dict) else None
            temporal = isinstance(ui, dict) and ui.get("inputType") == "temporal"
            for key in old:
                here = f"{path}/{rest.json_pointer_component(key)}"
                if key == "_valueConstraints" and temporal and settled is not None \
                        and isinstance(old[key], dict) and isinstance(new[key], dict):
                    difference = constraints_difference(old[key], new[key], settled, here)
                    if difference is not None:
                        return difference
                    continue
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    def constraints_difference(old: dict, new: dict, settled: str, path: str) -> Optional[str]:
        if set(old) | {"temporalType"} != set(new) | {"temporalType"}:
            return path
        for key in set(old) | set(new):
            here = f"{path}/{rest.json_pointer_component(key)}"
            if key == "temporalType":
                # An absent or empty type may take the settled value; a stated one may not move.
                if old.get(key):
                    if new.get(key) != old.get(key):
                        return here
                elif new.get(key) != settled:
                    return here
                continue
            if (key in old) != (key in new):
                return here
            difference = walk(old[key], new[key], here)
            if difference is not None:
                return difference
        return None

    return walk(before, after, "")


def kind_word(definition: Any) -> Optional[str]:
    """The kind a definition's ``@type`` names, where it names one.

    A JSON Schema subtree can hold an ``@type`` that is not an artifact type at all: inside a field's
    ``properties`` it is the object constraining an instance's own ``@type``, which is neither a
    string nor hashable, so it is read rather than looked up.
    """
    if not isinstance(definition, dict):
        return None
    at_type = definition.get(AT_TYPE)
    return KIND_WORD.get(at_type) if isinstance(at_type, str) else None


# The model fixes the head of a container's JSON Schema `required` array: `@context` then `@id`, then
# the rest. A container is the artifact's own account of what an instance must carry.
CONTAINER_AT_TYPES = frozenset({audit.TEMPLATE, rest.TEMPLATE_ELEMENT})


def is_container(definition: Any) -> bool:
    """Whether a definition is a template or an element.

    The ``@type`` is read as a string before it is looked up. A JSON Schema subtree can hold an
    ``@type`` that is not an artifact type at all — inside a field's ``properties`` it is the object
    constraining an instance's own ``@type`` — and an object is not hashable, so testing it for
    membership raises rather than answering.
    """
    if not isinstance(definition, dict):
        return False
    at_type = definition.get(AT_TYPE)
    return isinstance(at_type, str) and at_type in CONTAINER_AT_TYPES
MISSING_CONTEXT_REQUIRED_ERROR = r"^object instance has properties which are not allowed by the schema"


def require_context(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Put ``@context`` back at the head of a container's ``required`` array.

    A template or element states in ``required`` what an instance of it must carry, and the model
    fixes the first entries: ``@context`` before ``@id``. A container that lists ``@id`` and not
    ``@context`` describes an instance with no context at all, which is not a CEDAR instance, and the
    library reads the container under the wrong branch entirely — it stops matching the element
    schema, falls through to the field schema, and then reports every child as a property a field may
    not have. One absent entry, and the whole subtree is misread.

    The entry goes at the head rather than the end, which is where the model puts it and where the
    positions of the entries after it are counted from.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        required = definition.get("required")
        if is_container(definition) and isinstance(required, list) \
                and "@context" not in required:
            result["required"] = ["@context"] + list(required)
            changes.append({"path": f"{path}/required", "replaced": None, "wrote": "@context"})
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_required_context(before: Any, after: Any) -> Optional[str]:
    """The invariant: a required array gained only ``@context``, at its head, order otherwise kept."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            required = old.get("required")
            addable = is_container(old) and isinstance(required, list) \
                and "@context" not in required
            for key in old:
                here = f"{path}/{rest.json_pointer_component(key)}"
                if key == "required" and addable:
                    if new[key] != ["@context"] + list(old[key]):
                        return here
                    continue
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


# The name the model gave a date field before it gave one name to every temporal kind. The Template
# Designer still carries a branch for it, which is why artifacts hold it long after the rename.
LEGACY_TEMPORAL_INPUT_TYPE = "date"
LITERAL_INPUT_TYPE_ERROR = (r"^/(.*/)?_ui/inputType: does not have a value in the enumeration "
                            r"\['textfield', 'textarea'")


def rename_legacy_temporal_input_type(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give a field declared ``date`` the name the model now uses for a temporal field.

    ``date`` was the input type of a field holding a date before the model settled on ``temporal`` for
    every temporal kind, and the rename left stored artifacts behind. The Designer's own branch for it
    also shaped the field: it constrains ``@type`` as a bare URI and adds ``@type`` to ``required``,
    which is why a field written this way does not look like its modern siblings. Both of those the
    model still accepts; only the name does not.

    Nothing else is written. In particular no granularity or temporal type is invented: the field says
    it holds a date and not which kind of date, so the repair leaves it stating what it states, and the
    inventory goes on counting it among the temporal types only stored values can settle.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        ui = definition.get("_ui")
        properties = definition.get("properties")
        literal = isinstance(properties, dict) and "@value" in properties
        if definition.get(AT_TYPE) == rest.TEMPLATE_FIELD and literal and isinstance(ui, dict) \
                and ui.get("inputType") == LEGACY_TEMPORAL_INPUT_TYPE:
            result["_ui"]["inputType"] = "temporal"
            changes.append({"path": f"{path}/_ui/inputType",
                            "replaced": LEGACY_TEMPORAL_INPUT_TYPE, "wrote": "temporal"})
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_renamed_legacy_temporal_input_types(before: Any, after: Any) -> Optional[str]:
    """The invariant: only a literal field's ``date`` became ``temporal``, and nothing else moved."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            properties = old.get("properties")
            literal = isinstance(properties, dict) and "@value" in properties
            renameable = old.get(AT_TYPE) == rest.TEMPLATE_FIELD and literal
            for key in old:
                here = f"{path}/{rest.json_pointer_component(key)}"
                if key == "_ui" and isinstance(old[key], dict) and isinstance(new[key], dict):
                    difference = ui_difference(old[key], new[key], renameable, here)
                    if difference is not None:
                        return difference
                    continue
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    def ui_difference(old: dict, new: dict, renameable: bool, path: str) -> Optional[str]:
        if set(old) != set(new):
            return path
        for key in old:
            here = f"{path}/{rest.json_pointer_component(key)}"
            if key == "inputType" and new[key] != old[key]:
                if not renameable or old[key] != LEGACY_TEMPORAL_INPUT_TYPE \
                        or new[key] != "temporal":
                    return here
                continue
            difference = walk(old[key], new[key], here)
            if difference is not None:
                return difference
        return None

    return walk(before, after, "")


# The input types the model allows a field whose value is an IRI, and the text bounds only a field
# whose value is a literal may carry.
IRI_FIELD_INPUT_TYPES = frozenset({
    "link", "controlled-term", "ext-ror", "ext-orcid", "ext-pfas", "ext-rrid", "ext-pubmed",
    "ext-nih-grant-id", "ext-doi",
})
LITERAL_ONLY_CONSTRAINT_KEYS = ("minLength", "maxLength")
TERM_CONSTRAINT_KEYS = ("ontologies", "valueSets", "classes", "branches")
IRI_INPUT_TYPE_ERROR = (r"^/(.*/)?_ui/inputType: does not have a value in the enumeration "
                        r"\['link', 'controlled-term'")


def holds_an_iri_value(definition: Any) -> bool:
    """Whether a field's own value shape is an IRI rather than a literal.

    The shape is the field's account of what an instance may carry: ``@id`` for a term, ``@value``
    for a literal. It is the part a user cannot set by hand and an editor does not rewrite, which is
    why it is the reliable witness when the rest of the declaration disagrees with it.
    """
    if not isinstance(definition, dict) or definition.get(AT_TYPE) != rest.TEMPLATE_FIELD:
        return False
    properties = definition.get("properties")
    if not isinstance(properties, dict):
        return False
    return "@id" in properties and "@value" not in properties


def constrains_terms(definition: Any) -> bool:
    """Whether a field names ontologies, value sets, classes or branches to draw its terms from."""
    constraints = definition.get("_valueConstraints") if isinstance(definition, dict) else None
    if not isinstance(constraints, dict):
        return False
    return any(constraints.get(key) for key in TERM_CONSTRAINT_KEYS)


def settle_controlled_term_field(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Declare as a controlled-term field one whose value and constraints already are.

    A field states its kind three times: in the value shape under ``properties``, in the constraints
    it draws terms from, and in ``_ui.inputType``. Where the first two say a term and the third says
    a literal, the third is the one that moved, because an editor writes it and nothing else does.
    The type is read off the body rather than chosen: ``controlled-term`` is what a field drawing
    from ontologies, value sets, classes or branches is, as distinct from the other IRI input types,
    which take their value from somewhere no constraint names.

    The bounds a literal field may carry go at the same time. ``minLength`` and ``maxLength`` measure
    a string, and the model does not let a field holding an IRI state them; they are left over from
    the literal the field was declared as, and keeping them would describe a length nothing has.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        ui = definition.get("_ui")
        input_type = ui.get("inputType") if isinstance(ui, dict) else None
        if holds_an_iri_value(definition) and constrains_terms(definition) \
                and isinstance(input_type, str) and input_type not in IRI_FIELD_INPUT_TYPES:
            result["_ui"]["inputType"] = "controlled-term"
            changes.append({"path": f"{path}/_ui/inputType", "replaced": input_type,
                            "wrote": "controlled-term"})
            constraints = result.get("_valueConstraints")
            if isinstance(constraints, dict):
                for key in LITERAL_ONLY_CONSTRAINT_KEYS:
                    if key in constraints:
                        changes.append({"path": f"{path}/_valueConstraints/{key}",
                                        "replaced": constraints[key], "wrote": None})
                        del constraints[key]
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_settled_controlled_term_fields(before: Any, after: Any) -> Optional[str]:
    """The invariant: only a term-constrained IRI field's declaration moved, and only those parts."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            ui = old.get("_ui")
            input_type = ui.get("inputType") if isinstance(ui, dict) else None
            settleable = holds_an_iri_value(old) and constrains_terms(old) \
                and isinstance(input_type, str) and input_type not in IRI_FIELD_INPUT_TYPES
            for key in old:
                here = f"{path}/{rest.json_pointer_component(key)}"
                if key == "_ui" and settleable and isinstance(old[key], dict) \
                        and isinstance(new[key], dict):
                    difference = ui_difference(old[key], new[key], here)
                    if difference is not None:
                        return difference
                    continue
                if key == "_valueConstraints" and settleable and isinstance(old[key], dict) \
                        and isinstance(new[key], dict):
                    difference = constraints_difference(old[key], new[key], here)
                    if difference is not None:
                        return difference
                    continue
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    def ui_difference(old: dict, new: dict, path: str) -> Optional[str]:
        if set(old) != set(new):
            return path
        for key in old:
            here = f"{path}/{rest.json_pointer_component(key)}"
            if key == "inputType":
                if new[key] != old[key] and new[key] != "controlled-term":
                    return here
                continue
            difference = walk(old[key], new[key], here)
            if difference is not None:
                return difference
        return None

    def constraints_difference(old: dict, new: dict, path: str) -> Optional[str]:
        if set(new) != set(old) - set(LITERAL_ONLY_CONSTRAINT_KEYS) and set(new) != set(old):
            return path
        for key in new:
            here = f"{path}/{rest.json_pointer_component(key)}"
            if key not in old:
                return here
            difference = walk(old[key], new[key], here)
            if difference is not None:
                return difference
        return None

    return walk(before, after, "")


BLANK_PROPERTY_LABEL_ERROR = r"^/(.*/)?_ui/propertyLabels/.+: must be at least 1 characters long$"


def blank_orphan_property_labels(container: Any) -> list[str]:
    """The ``_ui.propertyLabels`` keys that name no child and carry no label.

    A label names a child for a reader. The model requires a non-empty one, so a blank label is not a
    way of hiding a heading; it is a value the artifact may not hold. Where the key also names no
    child the entry is what a deleted child left behind, and nothing is lost by removing it. A blank
    label on a child that still exists is a different repair, because the child's own name is the
    label to write and dropping the entry would throw that answer away.
    """
    ui = container.get("_ui") if isinstance(container, dict) else None
    labels = ui.get("propertyLabels") if isinstance(ui, dict) else None
    if not isinstance(labels, dict):
        return []
    declared = {name for name, _child, _multiple in container_children(container)}
    return [name for name, label in labels.items()
            if isinstance(label, str) and not label.strip() and name not in declared]


def empty_orphan_property_mappings(container: Any) -> list[str]:
    """The property mappings in a container's ``@context`` that name no child and give an empty IRI.

    A mapping says which property IRI a child's values carry. One that names no child is what a
    deleted or never-created child left behind, and one whose IRI is the empty string maps nothing:
    the readers refuse an empty property IRI. Where both hold, nothing reads the entry, so removing
    it changes nothing the artifact says. A mapping that names a child, however
    malformed, is left to a repair that can say which IRI the child should carry.
    """
    properties = container.get("properties") if isinstance(container, dict) else None
    context = properties.get("@context") if isinstance(properties, dict) else None
    mappings = context.get("properties") if isinstance(context, dict) else None
    if not isinstance(mappings, dict):
        return []
    declared = {name for name, _child, _multiple in container_children(container)}
    required = context.get("required") if isinstance(context.get("required"), list) else []
    return [name for name, mapping in mappings.items()
            if isinstance(mapping, dict) and mapping == {"enum": [""]}
            and name not in declared and name not in required]


def drop_empty_orphan_property_mappings(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove a property mapping that names no child and maps it to an empty IRI."""
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        for name in empty_orphan_property_mappings(container):
            del result["properties"]["@context"]["properties"][name]
            changes.append({"path": f"{path}/properties/@context/properties/{rest.json_pointer_component(name)}",
                            "replaced": container["properties"]["@context"]["properties"][name], "wrote": None})
        for name, child, multiple in container_children(container):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_dropped_empty_orphan_property_mappings(before: Any, after: Any) -> Optional[str]:
    """The invariant: every difference removes a mapping that names no child and maps to an empty IRI.

    Stated from the two documents, without the transform: a run applies the invariant to the
    transform's own output, so one that re-ran the transform could never fail. A mapping the repair
    should have removed and left behind is named too.
    """
    suffix = "/properties/@context/properties"
    for pointer, was, now in differences(before, after):
        parent, name = pointer_parent(pointer)
        if now is not ABSENT or not parent.endswith(suffix) \
                or name not in empty_orphan_property_mappings(node_at(before, parent[:-len(suffix)])):
            return pointer

    def remaining(container: Any, path: str) -> Optional[str]:
        if not isinstance(container, dict):
            return None
        for name in empty_orphan_property_mappings(container):
            return f"{path}{suffix}/{rest.json_pointer_component(name)}"
        for name, child, multiple in container_children(container):
            declared = rest.child_path(path, name)
            found = remaining(child, f"{declared}/items" if multiple else declared)
            if found is not None:
                return found
        return None

    return remaining(after, "")


def drop_blank_orphan_property_labels(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove a blank property label left behind by a child that no longer exists."""
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        for name in blank_orphan_property_labels(container):
            del result["_ui"]["propertyLabels"][name]
            changes.append({"path": f"{path}/_ui/propertyLabels/"
                                    f"{rest.json_pointer_component(name)}",
                            "replaced": container["_ui"]["propertyLabels"][name], "wrote": None})
        for name, child, multiple in container_children(container):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_dropped_blank_orphan_property_labels(before: Any, after: Any) -> Optional[str]:
    """The invariant: only a blank label naming no child went, and nothing else moved."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            droppable = set(blank_orphan_property_labels(old))
            for key in old:
                here = f"{path}/{rest.json_pointer_component(key)}"
                if key == "_ui" and droppable and isinstance(old[key], dict) \
                        and isinstance(new[key], dict):
                    difference = ui_difference(old[key], new[key], droppable, here)
                    if difference is not None:
                        return difference
                    continue
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    def ui_difference(old: dict, new: dict, droppable: set[str], path: str) -> Optional[str]:
        if set(old) != set(new):
            return path
        for key in old:
            here = f"{path}/{rest.json_pointer_component(key)}"
            if key != "propertyLabels":
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
                continue
            if not isinstance(old[key], dict) or not isinstance(new[key], dict):
                return None if old[key] == new[key] else here
            if set(new[key]) != set(old[key]) - droppable:
                return here
            for name in new[key]:
                if new[key][name] != old[key][name]:
                    return f"{here}/{rest.json_pointer_component(name)}"
        return None

    return walk(before, after, "")


MISSING_ACTION_SOURCE_ERROR = r"^object has missing required properties \(\['source'\]\)$"


def action_source_index(constraints: Any) -> dict[str, str]:
    """The acronym each constrained ontology, value set, class or branch is known by, keyed by its URI.

    An action names what it acted on by URI; the constraint entry beside it carries the acronym under
    whichever key its kind uses — ``source`` for a class, ``acronym`` for an ontology, ``vsCollection``
    for a value set.
    """
    index: dict[str, str] = {}
    if not isinstance(constraints, dict):
        return index
    for key in audit.CONSTRAINT_KEYS:
        for entry in constraints.get(key) or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("uri"), str):
                continue
            acronym = entry.get("source") or entry.get("acronym") or entry.get("vsCollection")
            if isinstance(acronym, str) and acronym:
                index.setdefault(entry["uri"], acronym)
    return index


def settled_action_source(action: Any, index: dict[str, str]) -> Optional[str]:
    """The acronym an action's own URIs resolve to, where the field still constrains what it names."""
    if not isinstance(action, dict):
        return None
    for key in ("sourceUri", "termUri"):
        value = action.get(key)
        if isinstance(value, str) and value in index:
            return index[value]
    return None


def settle_constraint_actions(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give an action the source it names, or drop it where it names nothing the field still holds.

    An action records an edit to the term list a controlled-term field offers: a term moved to a
    position, or removed from the list. The model requires five keys on one, and ``source`` — the
    acronym of the collection the term came from — is the one some editors left out. ``sourceUri``
    is not that key under another name: it identifies what the term was picked from, an ontology, a
    branch, a value set, or the literal ``template`` where the list was built in place.

    The acronym is read off the field rather than chosen, by matching the action's own URIs against
    the constraint entries beside it. An action naming something the field no longer constrains is
    dropped instead: there is no list for it to act on, so it changes nothing today, and completing it
    would mean inventing the collection it once referred to. Positions are left as they stand, since a
    move names an absolute index into a list the remaining actions still describe.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        constraints = result.get("_valueConstraints")
        actions = constraints.get("actions") if isinstance(constraints, dict) else None
        if isinstance(actions, list):
            index = action_source_index(constraints)
            kept: list[Any] = []
            for position, action in enumerate(actions):
                where = f"{path}/_valueConstraints/actions/{position}"
                if not isinstance(action, dict) or "source" in action:
                    kept.append(action)
                    continue
                acronym = settled_action_source(action, index)
                if acronym is None:
                    changes.append({"path": where, "replaced": action.get("termUri"), "wrote": None,
                                    "reason": "names nothing the field still constrains"})
                    continue
                settled = dict(action)
                settled["source"] = acronym
                kept.append(settled)
                changes.append({"path": f"{where}/source", "replaced": None, "wrote": acronym})
            if changes:
                constraints["actions"] = kept
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_settled_constraint_actions(before: Any, after: Any) -> Optional[str]:
    """The invariant: an action kept its order and gained only a source the field itself names.

    Stated as properties rather than by recomputing the transform: what survives is a subsequence of
    what was there, each survivor differs by at most the one key, and what did not survive had no
    source and resolved to nothing.
    """

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            for key in old:
                here = f"{path}/{rest.json_pointer_component(key)}"
                if key == "_valueConstraints" and isinstance(old[key], dict) \
                        and isinstance(new[key], dict):
                    difference = constraints_difference(old[key], new[key], here)
                    if difference is not None:
                        return difference
                    continue
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    def constraints_difference(old: dict, new: dict, path: str) -> Optional[str]:
        if set(old) != set(new):
            return path
        for key in old:
            here = f"{path}/{rest.json_pointer_component(key)}"
            if key != "actions":
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
                continue
            if not isinstance(old[key], list) or not isinstance(new[key], list):
                return None if old[key] == new[key] else here
            difference = actions_difference(old[key], new[key], action_source_index(old), here)
            if difference is not None:
                return difference
        return None

    def actions_difference(old: list, new: list, index: dict[str, str],
                           path: str) -> Optional[str]:
        remaining = list(new)
        for position, action in enumerate(old):
            here = f"{path}/{position}"
            settled = settled_action_source(action, index)
            if remaining and action_survives(action, remaining[0], settled):
                remaining.pop(0)
                continue
            # Dropped: only an action with no source that resolves to nothing may go.
            if not isinstance(action, dict) or "source" in action or settled is not None:
                return here
        return path if remaining else None

    def action_survives(old: Any, new: Any, settled: Optional[str]) -> bool:
        if old == new:
            return True
        if not isinstance(old, dict) or not isinstance(new, dict):
            return False
        if "source" in old or settled is None:
            return False
        return set(new) == set(old) | {"source"} and new["source"] == settled \
            and all(new[key] == old[key] for key in old)

    return walk(before, after, "")


# The input types a static field deploys. A static field renders and holds nothing, so unlike
# `attribute-value` — which does not serialize either, but is a field with a value — these say the
# definition carrying one is static.
STATIC_INPUT_TYPES = frozenset({"page-break", "section-break", "richtext", "image", "youtube"})
STATIC_INPUT_TYPE_ERROR = r"^/(.*/)?_ui/inputType: does not have a value in the enumeration"


def reclassify_static_field(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give a definition that is a static field in every respect but its ``@type`` that type.

    The Designer converts a field to a static type without revisiting everything the change implies,
    which is the same mechanism that leaves a static field named in ``required``. Here it leaves the
    original ``@type``, so the library reads the definition as an ordinary field and then finds it
    missing the ``properties`` and ``_valueConstraints`` an ordinary field must have, carrying a
    ``_ui._content`` only a static field may carry, and naming an ``inputType`` that is not among
    those a field holding a value can take. One key is wrong; the four complaints are its shadow.

    The type is read off the definition rather than chosen: it is written only where the input type is
    a static one and the definition has neither the value shape nor the constraints an ordinary field
    is defined by. A definition holding either of those is a different case, because the type would
    then contradict the rest of the body instead of agreeing with it.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        ui = definition.get("_ui")
        input_type = ui.get("inputType") if isinstance(ui, dict) else None
        if definition.get(AT_TYPE) == rest.TEMPLATE_FIELD and input_type in STATIC_INPUT_TYPES \
                and "properties" not in definition and "_valueConstraints" not in definition:
            result[AT_TYPE] = STATIC_AT_TYPE
            changes.append({"path": f"{path}/{rest.json_pointer_component(AT_TYPE)}",
                            "replaced": rest.TEMPLATE_FIELD, "wrote": STATIC_AT_TYPE,
                            "inputType": input_type})
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    # An artifact with nothing to reclassify reports no change rather than refusing: the tool reruns
    # every transform over the stored body to confirm a write, and a refusal there reads as a failure.
    return walk(copy.deepcopy(artifact), ""), changes


def only_reclassified_static_fields(before: Any, after: Any) -> Optional[str]:
    """The invariant: only a static definition's @type moved, from field to static field."""

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(old) != set(new):
                return path or "/"
            ui = old.get("_ui")
            input_type = ui.get("inputType") if isinstance(ui, dict) else None
            reclassifiable = old.get(AT_TYPE) == rest.TEMPLATE_FIELD \
                and input_type in STATIC_INPUT_TYPES \
                and "properties" not in old and "_valueConstraints" not in old
            for key in old:
                here = f"{path}/{rest.json_pointer_component(key)}"
                if key == AT_TYPE and new[key] != old[key]:
                    if not reclassifiable or new[key] != STATIC_AT_TYPE:
                        return here
                    continue
                difference = walk(old[key], new[key], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def canonical_title(definition: Any) -> Optional[str]:
    """The title a definition's own ``@type`` and ``schema:name`` compose, where both are usable."""
    kind = kind_word(definition)
    name = definition.get("schema:name") if isinstance(definition, dict) else None
    if kind is None or not isinstance(name, str) or not name.strip():
        return None
    return f"{name} {kind} schema"


def derive_title(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Compose every definition's JSON Schema title from its own name, as an ordinary write does.

    The title is derived metadata rather than an authored value, and a stale one records a name the
    definition no longer has. A template states a title on each embedded field and element as well as
    at its root, and the server rewrites only the artifact's own, so an embedded child keeps whatever
    its generator gave it however far that has drifted. Each title here is composed from the name
    beside it, never from an ancestor's.

    A definition whose ``@type`` names no kind, or that has no usable name, is left alone: there is
    nothing to compose from, and guessing would write a title that asserts a name the definition does
    not have. Refusing the artifact outright is reserved for the case where that is all there is to
    do. The description is never touched, since it carries the generator's signature the audits read.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(definition: Any, path: str) -> Any:
        if not isinstance(definition, dict):
            return definition
        result = copy.deepcopy(definition)
        expected = canonical_title(definition)
        if expected is not None and definition.get("title") != expected:
            result["title"] = expected
            changes.append({"path": f"{path}/title", "replaced": definition.get("title"),
                            "wrote": expected})
        for name, child, multiple in container_children(definition):
            declared = rest.child_path(path, name)
            repaired = walk(child, f"{declared}/items" if multiple else declared)
            if multiple:
                result["properties"][name]["items"] = repaired
            else:
                result["properties"][name] = repaired
        return result

    titled = walk(copy.deepcopy(artifact), "")
    if not changes and canonical_title(artifact) is None:
        if kind_word(artifact) is None:
            raise TransformRefused(
                f"@type {artifact.get(AT_TYPE)!r} names no kind a title is composed from")
        raise TransformRefused("artifact has no usable schema:name to compose a title from")
    return titled, changes


def only_derived_title(before: Any, after: Any) -> Optional[str]:
    """The invariant: every title that moved became the one its own definition composes.

    The walk follows the same path the transform does, definition to declared child, rather than
    descending every dict. A container may declare a child literally named ``title``, and only the
    traversal says whether a key of that name is the JSON Schema keyword or a child's key.
    """

    def definition_difference(old: Any, new: Any, path: str) -> Optional[str]:
        if not isinstance(old, dict) or not isinstance(new, dict):
            return path or "/"
        if set(old) | {"title"} != set(new) | {"title"}:
            return path or "/"
        expected = canonical_title(old)
        children = {name for name, _child, _multiple in container_children(old)}
        for key in set(old) | set(new):
            here = f"{path}/{rest.json_pointer_component(key)}"
            if key == "title":
                if new.get(key) != old.get(key) and new.get(key) != expected:
                    return here
                continue
            if (key in old) != (key in new):
                return here
            if key == "properties" and children \
                    and isinstance(old[key], dict) and isinstance(new[key], dict):
                difference = properties_difference(old, old[key], new[key], here)
                if difference is not None:
                    return difference
                continue
            if type(old[key]) is not type(new[key]) or old[key] != new[key]:
                return here
        return None

    def properties_difference(container: dict, old: dict, new: dict, path: str) -> Optional[str]:
        if set(old) != set(new):
            return path
        multiple_by_name = {name: multiple for name, _child, multiple in container_children(container)}
        for name in old:
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name not in multiple_by_name:
                if type(old[name]) is not type(new[name]) or old[name] != new[name]:
                    return here
                continue
            if not multiple_by_name[name]:
                difference = definition_difference(old[name], new[name], here)
                if difference is not None:
                    return difference
                continue
            # A multi-instance child is an array wrapper; only the definition under items may move.
            if not isinstance(old[name], dict) or not isinstance(new[name], dict) \
                    or set(old[name]) != set(new[name]):
                return here
            for key in old[name]:
                there = f"{here}/{rest.json_pointer_component(key)}"
                if key == "items":
                    difference = definition_difference(old[name][key], new[name][key], there)
                    if difference is not None:
                        return difference
                    continue
                if type(old[name][key]) is not type(new[name][key]) or old[name][key] != new[name][key]:
                    return there
        return None

    return definition_difference(before, after, "")


class GuardedBridge:
    """The validation bridge, made safe to call from several workers at once.

    The JVM answers one request at a time over a single pipe, so concurrent callers would interleave
    on it and desynchronise the protocol. Everything expensive about a repair is network latency, and
    validation is about a millisecond against roughly four hundred of round trips, so holding one lock
    across it costs almost nothing while letting the waiting happen in parallel.

    Restarting is guarded by the same lock: a bridge that died takes every in-flight validation with
    it, and only one worker should rebuild it.
    """

    def __init__(self, bridge: audit.ValidationBridge, max_restarts: int):
        self._bridge = bridge
        self._lock = threading.Lock()
        self._max_restarts = max_restarts
        self._restarts = 0

    @property
    def hello(self) -> dict[str, Any]:
        return self._bridge.hello

    @property
    def starts(self) -> int:
        return self._bridge.starts

    def validate(self, kind: str, artifact: Any, template_id: Optional[str] = None) -> dict[str, Any]:
        with self._lock:
            self._ensure_running()
            return self._bridge.validate(kind, artifact, template_id)

    def cache_template(self, template_id: str, template: dict) -> dict[str, Any]:
        with self._lock:
            self._ensure_running()
            return self._bridge.cache_template(template_id, template)

    def _ensure_running(self) -> None:
        if self._bridge.process is not None:
            return
        self._restarts += 1
        if self._restarts > self._max_restarts:
            raise audit.BridgeError(f"bridge failed {self._restarts} times; giving up")
        print(f"! restarting the validation bridge ({self._restarts}/{self._max_restarts})",
              file=sys.stderr)
        self._bridge.start()

    def close(self) -> None:
        with self._lock:
            self._bridge.close()


class GuardedResolver:
    """The template resolver, made safe to share. Its caches are ordinary dicts."""

    def __init__(self, resolver: audit.TemplateResolver):
        self._resolver = resolver
        self._lock = threading.Lock()

    @property
    def unresolved(self) -> dict[str, Any]:
        return self._resolver.unresolved

    def fetch_body(self, template_id: str) -> Optional[dict]:
        with self._lock:
            return self._resolver.fetch_body(template_id)

    def ensure_cached_in_bridge(self, template_id: str) -> bool:
        with self._lock:
            return self._resolver.ensure_cached_in_bridge(template_id)


class TransformRefused(Exception):
    """The artifact is not one this repair can speak for, so it is reported rather than written."""


def identifier_base(artifact: Any) -> str:
    """The deployment's identifier prefix, read from the artifact's own root identifier.

    Deriving it rather than configuring it keeps a repair correct on any deployment, and refuses an
    artifact whose root identifier is not the shape every minted identifier is built from.
    """
    root = artifact.get(AT_ID) if isinstance(artifact, dict) else None
    if not isinstance(root, str) or not rest.is_absolute_iri(root):
        raise TransformRefused("the artifact root has no absolute @id to derive an identifier base from")
    for segment in ROOT_SEGMENTS:
        marker = "/" + segment
        position = root.rfind(marker)
        if position != -1:
            return root[:position + 1]
    raise TransformRefused(f"root @id {root!r} carries no recognised artifact path segment")


def child_id_segment(child: Any) -> str:
    """Element or field, by the same test the server applies before it mints.

    The prefix must say what the child actually is. An element given a field's prefix is never
    repaired afterwards, because the wrong identifier is well formed and no longer temporary.
    """
    at_type = child.get(AT_TYPE) if isinstance(child, dict) else None
    return ELEMENT_SEGMENT if at_type == ELEMENT_AT_TYPE else FIELD_SEGMENT


def is_freshly_minted(value: Any, child: Any, base: str) -> bool:
    expected = base + child_id_segment(child)
    if not isinstance(value, str) or not value.startswith(expected):
        return False
    return bool(UUID_PATTERN.match(value[len(expected):]))


def mint_child_ids(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give every child whose own identifier is unusable a fresh absolute one, at every depth.

    This is what the server does on an ordinary write and cannot do on a verbatim one, which is why
    an artifact carrying such a child refuses the verbatim write a repair needs. Usability is decided
    by the server's own test, so a child it would leave alone is left alone here.

    The replaced value is recorded because minting destroys it and nothing else in the stack keeps
    it. A child that already holds an absolute identifier keeps it, so a second run changes nothing.
    """
    base = identifier_base(artifact)
    minted: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        for name, child, multiple, error in rest.direct_schema_children(container):
            if error or child is None:
                continue
            declared_path = rest.child_path(path, name)
            actual_path = f"{declared_path}/items" if multiple else declared_path
            repaired_child = walk(child, actual_path)
            identifier = repaired_child.get(AT_ID)
            if not rest.server_considers_child_id_usable(identifier):
                fresh = base + child_id_segment(repaired_child) + str(uuid.uuid4())
                minted.append({"path": f"{actual_path}/{rest.json_pointer_component(AT_ID)}",
                               "replaced": identifier, "wrote": fresh,
                               "kind": "element" if child_id_segment(repaired_child) == ELEMENT_SEGMENT
                                       else "field"})
                repaired_child[AT_ID] = fresh
            if multiple:
                result["properties"][name]["items"] = repaired_child
            else:
                result["properties"][name] = repaired_child
        return result

    return walk(copy.deepcopy(artifact), ""), minted


def only_minted_child_ids(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only differences are child identifiers that were unusable and are now correct.

    An identifier the server would have accepted must not move, a minted one must carry the prefix its
    child's type requires, and nothing else in the document may differ.
    """
    base = identifier_base(before)

    def walk(old: Any, new: Any, path: str) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            for name in set(old) | set(new):
                here = f"{path}/{rest.json_pointer_component(name)}"
                present_before, present_after = name in old, name in new
                if name == AT_ID and (not present_before or old.get(name) != new.get(name)):
                    if not present_after:
                        return here
                    if rest.server_considers_child_id_usable(old.get(name)):
                        return here
                    if not is_freshly_minted(new[name], new, base):
                        return here
                    continue
                if present_before != present_after:
                    return here
                difference = walk(old[name], new[name], here)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return None if type(old) is type(new) and old == new else (path or "/")

    return walk(before, after, "")


def context_properties(container: Any) -> Optional[dict]:
    properties = container.get("properties") if isinstance(container, dict) else None
    context = properties.get("@context") if isinstance(properties, dict) else None
    mapping = context.get("properties") if isinstance(context, dict) else None
    return mapping if isinstance(mapping, dict) else None


def mapped_property_iri(mapping: Any) -> tuple[bool, Any]:
    """(present, value) for one child's mapping, where an unusable value is what this repair replaces."""
    if not isinstance(mapping, dict):
        return False, mapping
    values = mapping.get("enum")
    if not isinstance(values, list) or len(values) != 1:
        return False, values
    return True, values[0]


def mint_property_iris(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Replace a child's property IRI where the stored one is present but not an absolute IRI.

    This is the only property-IRI defect the validator rejects, and in production the stored value is
    always the empty string. A mapping that is absent altogether is deliberately out of scope: the
    validator accepts it, and adding one is not the same decision, because the server pairs a new
    mapping with an entry in ``@context.required`` that an existing instance may not satisfy.

    A property IRI is what an instance's own ``@context`` must match, so unlike a child identifier this
    cannot be minted freely. Exclude any artifact whose instances rely on the stored value; the
    ``--exclude-ids`` list exists for that.
    """
    minted: list[dict[str, Any]] = []

    def walk(container: Any, path: str) -> Any:
        if not isinstance(container, dict):
            return container
        result = copy.deepcopy(container)
        mapping = context_properties(result)
        for name, child, multiple, error in rest.direct_schema_children(container):
            if error or child is None:
                continue
            declared_path = rest.child_path(path, name)
            actual_path = f"{declared_path}/items" if multiple else declared_path
            repaired_child = walk(child, actual_path)
            if multiple:
                result["properties"][name]["items"] = repaired_child
            else:
                result["properties"][name] = repaired_child
            if mapping is None:
                continue
            present, value = mapped_property_iri(mapping.get(name))
            if not present or rest.is_absolute_iri(value):
                continue
            fresh = PROPERTY_IRI_PREFIX + str(uuid.uuid4())
            minted.append({
                "path": f"{path}/properties/@context/properties/"
                        f"{rest.json_pointer_component(name)}/enum/0",
                "replaced": value, "wrote": fresh, "child": name})
            mapping[name] = {**mapping[name], "enum": [fresh]}
        return result

    return walk(copy.deepcopy(artifact), ""), minted


def only_minted_property_iris(before: Any, after: Any) -> Optional[str]:
    """The invariant: every difference is one mapping's single enum value, unusable before and minted now."""

    def walk(old: Any, new: Any, path: str, in_enum_of: Optional[str]) -> Optional[str]:
        if isinstance(old, dict):
            if not isinstance(new, dict):
                return path or "/"
            for name in set(old) | set(new):
                here = f"{path}/{rest.json_pointer_component(name)}"
                if (name in old) != (name in new):
                    return here
                nested = name if name == "enum" else in_enum_of
                difference = walk(old[name], new[name], here, nested)
                if difference is not None:
                    return difference
            return None
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path or "/"
            for index, value in enumerate(old):
                difference = walk(value, new[index], f"{path}/{index}", in_enum_of)
                if difference is not None:
                    return difference
            return None
        if type(old) is type(new) and old == new:
            return None
        # The single value of a child's enum may move, and only from unusable to a minted IRI.
        if in_enum_of != "enum" or "/properties/@context/properties/" not in path:
            return path or "/"
        if rest.is_absolute_iri(old):
            return path or "/"
        if not isinstance(new, str) or not new.startswith(PROPERTY_IRI_PREFIX) \
                or not UUID_PATTERN.match(new[len(PROPERTY_IRI_PREFIX):]):
            return path or "/"
        return None

    return walk(before, after, "", None)


# An element occurrence carries its own `@context`, so the complaint names the route to it —
# "/Person/@context/ORCID: ..." — and a pattern anchored on the top-level one selects none of
# those. The repair walks every depth; its pattern has to reach as far.
CONTEXT_ENUM_ERROR = r".*@context/.+: does not have a value in the enumeration"


def instance_context_expectations(container: Any) -> dict[str, str]:
    """What a schema container says each of its children's property IRIs must be."""
    expected: dict[str, str] = {}
    mapping = context_properties(container)
    if not isinstance(mapping, dict):
        return expected
    for name, entry in mapping.items():
        present, value = mapped_property_iri(entry)
        if present and rest.is_absolute_iri(value):
            expected[name] = value
    return expected


UNDECLARED_KEY_ERROR = r"^object instance has properties which are not allowed by the schema"
# The same stray key reads as a type complaint when the template spells `additionalProperties` as a
# schema rather than as `false`: an instance property that is not declared has to match that schema,
# and `bibo:status` holding the string it is reads as "string found, object expected". Located at
# one of the two keys, so a stray property of any other name is still none of this repair's business.
SCHEMA_ONLY_KEY_ERROR = (r"^(?:object instance has properties which are not allowed by the schema"
                         r"|/(?:pav:version|bibo:status): )")
# A records file is searched with `re.match`, which anchors at the start of the message. These
# complaints name their location first — "/Date: object found, array expected" — so a pattern that
# describes only the complaint would select nothing at all.
ARRAY_EXPECTED_ERROR = r".*array expected"
OBJECT_EXPECTED_ERROR = r".*object expected"
VALUE_SHAPE_ERROR = r".*@value"
NOT_A_DATE_ERROR = r"^Not a valid xsd:date\.$"
DATATYPE_MISMATCH_ERROR = r"^The literal datatype does not match "
NOT_AN_ABSOLUTE_IRI_ERROR = r"^Not a valid absolute IRI\.$"
NOT_A_VALUE_ERROR = r"^Not a valid (?:xsd:|absolute IRI)"
TYPE_EXPECTED_ERROR = r".*expected"


def carries_a_value(value: Any) -> bool:
    """Conservatively recognize content, including IRI-only values and structural identities.

    Without a declaration an @id cannot safely be classified as merely structural.
    Datatype metadata alone does not make a null literal populated.
    """
    if value in (None, "", [], {}):
        return False
    if isinstance(value, dict):
        return any(carries_a_value(inner) for key, inner in value.items()
                   if key not in {"@type", "@context"})
    if isinstance(value, list):
        return any(carries_a_value(inner) for inner in value)
    return True


def superseded_keys(instance: Any, declared: set[str]) -> dict[str, str]:
    """Duplicate assertions: the same explicit property IRI and the same typed JSON value.

    Equal values under different predicates are independent facts, not evidence of a rename.
    Complex context definitions are deliberately left for an explicit migration.
    """
    if not isinstance(instance, dict):
        return {}
    superseded = {}
    context = instance.get("@context")
    if not isinstance(context, dict):
        return superseded
    for key, value in instance.items():
        if key in declared or key.startswith("@") or ":" in key or not carries_a_value(value):
            continue
        predicate = context.get(key)
        if not rest.is_absolute_iri(predicate):
            continue
        for name in sorted(declared):
            if name in instance and context.get(name) == predicate \
                    and json_equal(instance[name], value):
                superseded[key] = name
                break
    return superseded


def explicitly_empty(value: Any) -> bool:
    """Only shapes that assert no value; never identities, labels or unknown metadata."""
    return value == {} or value == [] or (isinstance(value, dict)
        and set(value) <= {"@value", "@type"} and "@value" in value
        and value["@value"] is None
        and ("@type" not in value or isinstance(value["@type"], str)))


def drop_empty_undeclared_keys(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove empty undeclared top-level slots, preserving attribute-group members."""
    if not isinstance(instance, dict) or not isinstance(template, dict):
        raise TransformRefused("instance and template must be objects")
    declared = set(template.get("properties", {}))
    # Attribute-value groups name sibling fields in a string array. Those dynamic names need
    # not appear in properties: even a null member is still referenced by the group. Preserve
    # every possible reference, including when the group's own declaration is malformed.
    referenced = {name for value in instance.values() if isinstance(value, list)
                  for name in value if isinstance(name, str)}
    result = copy.deepcopy(instance)
    changes = []
    for key, value in instance.items():
        if key in declared or key in referenced or key.startswith("@") or ":" in key \
                or not explicitly_empty(value):
            continue
        del result[key]
        if isinstance(result.get("@context"), dict):
            result["@context"].pop(key, None)
        changes.append({"path": f"/{rest.json_pointer_component(key)}", "replaced": value,
                        "wrote": None})
    return result, changes


def only_dropped_empty_undeclared_keys(before: Any, after: Any, template: Any) -> Optional[str]:
    if not all(isinstance(x, dict) for x in (before, after, template)):
        return "/"
    removed = set(before) - set(after)
    for key in removed:
        if key in template.get("properties", {}) or key.startswith("@") or ":" in key \
                or not explicitly_empty(before[key]):
            return f"/{rest.json_pointer_component(key)}"
        if any(isinstance(value, list) and key in value for value in before.values()):
            return f"/{rest.json_pointer_component(key)}"
    restored = copy.deepcopy(after)
    for key in removed:
        restored[key] = before[key]
    if isinstance(before.get("@context"), dict) and isinstance(restored.get("@context"), dict):
        for key in removed:
            if key in before["@context"]:
                if key in restored["@context"]:
                    return "/@context"
                restored["@context"][key] = before["@context"][key]
    difference = next(differences(before, restored), None)
    return difference[0] if difference else None


def complete_empty_literal(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Add explicit null only to an otherwise empty literal slot whose schema permits null."""
    result = copy.deepcopy(instance)
    changes = []
    def fill(value: Any, definition: dict, path: str) -> Any:
        allowed = definition.get("properties", {}).get("@value", {}).get("type")
        if isinstance(value, dict) and set(value) <= {"@type"} \
                and (allowed == "null" or isinstance(allowed, list) and "null" in allowed):
            value["@value"] = None
            changes.append({"path": path + "/@value", "replaced": None, "wrote": None})
        return value
    return walk_instance(result, template, "", fill), changes


def context_name_used(node: Any, name: str) -> bool:
    """Conservatively retain terms used as keys, compact IRIs or attribute-group members."""
    if isinstance(node, str):
        return node == name or node.startswith(name + ":")
    if isinstance(node, list):
        return any(context_name_used(value, name) for value in node)
    if isinstance(node, dict):
        return any(context_name_used(key, name) or context_name_used(value, name)
                   for key, value in node.items())
    return False


def drop_unused_instance_context(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove only undeclared simple context terms that nothing in their scope references."""
    if not isinstance(instance, dict) or not isinstance(template, dict):
        raise TransformRefused("instance and template must be objects")
    changes = []
    def walk(node: Any, schema: Any, path: str) -> Any:
        if not isinstance(node, dict):
            return node
        result = copy.deepcopy(node)
        context = node.get("@context")
        declared = schema.get("properties", {}).get("@context", {}).get("properties", {})
        if isinstance(context, dict) and isinstance(declared, dict):
            for name, value in context.items():
                if name in declared or name.startswith("@") or ":" in name \
                        or not rest.is_absolute_iri(value):
                    continue
                scope = copy.deepcopy(node)
                del scope['@context'][name]
                if context_name_used(scope, name):
                    continue
                del result['@context'][name]
                changes.append({'path': f'{path}/@context/{rest.json_pointer_component(name)}',
                                'replaced': value, 'wrote': None})
        for name, child, multiple in container_children(schema):
            if not is_element(child) or name not in result:
                continue
            value = result[name]
            here = f'{path}/{rest.json_pointer_component(name)}'
            if multiple and isinstance(value, list):
                result[name] = [walk(item, child, f'{here}/{index}') for index, item in enumerate(value)]
            elif not multiple and isinstance(value, dict):
                result[name] = walk(value, child, here)
        return result
    return walk(instance, template, ''), changes



def orphan_context_terms(node: Any, schema: Any) -> list[str]:
    """The terms an instance's ``@context`` maps that its template declares for no child it has.

    The template's ``@context`` may declare a term, such as ``id``, that no child carries, and the
    library drops it the next time it writes the template. An instance mapping the term stays valid
    against the stored template and turns invalid against the written one, whose ``@context`` admits
    nothing undeclared. Only a simple term the template does not require is returned, and only where
    nothing in the instance's scope uses it.
    """
    context = node.get("@context") if isinstance(node, dict) else None
    shape = schema.get("properties", {}).get("@context", {}) if isinstance(schema, dict) else {}
    declared, required = shape.get("properties"), shape.get("required") or []
    if not isinstance(context, dict) or not isinstance(declared, dict):
        return []
    children = {name for name, _child, _multiple in container_children(schema)}
    orphans = []
    for name, value in context.items():
        if name not in declared or name in children or name in required or name.startswith("@") \
                or ":" in name or not rest.is_absolute_iri(value):
            continue
        scope = copy.deepcopy(node)
        del scope["@context"][name]
        if not context_name_used(scope, name):
            orphans.append(name)
    return orphans


def drop_orphan_instance_context(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove the context terms an instance maps for no child its template declares.

    ``drop-unused-instance-context`` leaves alone a term the template's ``@context`` declares. This
    one removes such a term where the declaration is an orphan, as ``orphan_context_terms`` says, so
    the instance stays valid when the template is next written.
    """
    if not isinstance(instance, dict) or not isinstance(template, dict):
        raise TransformRefused("instance and template must be objects")
    changes = []

    def walk(node: Any, schema: Any, path: str) -> Any:
        if not isinstance(node, dict):
            return node
        result = copy.deepcopy(node)
        for name in orphan_context_terms(node, schema):
            changes.append({"path": f"{path}/@context/{rest.json_pointer_component(name)}",
                            "replaced": result["@context"].pop(name), "wrote": None})
        for name, child, multiple in container_children(schema):
            if not is_element(child) or name not in result:
                continue
            value = result[name]
            here = f"{path}/{rest.json_pointer_component(name)}"
            if multiple and isinstance(value, list):
                result[name] = [walk(item, child, f"{here}/{index}") for index, item in enumerate(value)]
            elif not multiple and isinstance(value, dict):
                result[name] = walk(value, child, here)
        return result
    return walk(instance, template, ""), changes


def only_dropped_orphan_context(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change removes a term ``orphan_context_terms`` names in the stored body."""
    for path, _old, new in differences(before, after):
        context_path, _, encoded = path.rpartition("/")
        if not context_path.endswith("/@context") or new is not ABSENT:
            return path or "/"
        scope_path = context_path[:-len("/@context")]
        schema = template if not scope_path else declaration_at(template, scope_path)
        scope = before if not scope_path else value_at(before, scope_path)
        if encoded.replace("~1", "/").replace("~0", "~") not in orphan_context_terms(scope, schema):
            return path
    return None

def without_shadowing_subtrees(node: Any, name: str, top: bool = True) -> Any:
    """A copy of ``node`` without the objects below it whose own ``@context`` maps ``name``.

    Inside such an object the name is that object's own mapping, so a use there says nothing about
    whether a mapping further out is needed.
    """
    if isinstance(node, list):
        return [without_shadowing_subtrees(item, name, False) for item in node]
    if not isinstance(node, dict):
        return node
    if not top and isinstance(node.get("@context"), dict) and name in node["@context"]:
        return None
    return {key: without_shadowing_subtrees(value, name, False) for key, value in node.items()}


def drop_shadowed_instance_context(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove an undeclared context term whose only uses sit inside objects that map it themselves.

    ``drop-unused-instance-context`` keeps a term that anything in its scope uses, which is right
    until the user is an element mapping the same name in its own ``@context``: there the inner
    mapping applies, and the outer one is used by nothing.
    """
    if not isinstance(instance, dict) or not isinstance(template, dict):
        raise TransformRefused("instance and template must be objects")
    changes = []

    def walk(node: Any, schema: Any, path: str) -> Any:
        if not isinstance(node, dict):
            return node
        result = copy.deepcopy(node)
        context = node.get("@context")
        declared = schema.get("properties", {}).get("@context", {}).get("properties", {})
        if isinstance(context, dict) and isinstance(declared, dict):
            for name, value in context.items():
                if name in declared or name.startswith("@") or ":" in name or not rest.is_absolute_iri(value):
                    continue
                scope = copy.deepcopy(node)
                del scope["@context"][name]
                if context_name_used(without_shadowing_subtrees(scope, name), name):
                    continue
                del result["@context"][name]
                changes.append({"path": f"{path}/@context/{rest.json_pointer_component(name)}",
                                "replaced": value, "wrote": None})
        for name, child, multiple in container_children(schema):
            if not is_element(child) or name not in result:
                continue
            value = result[name]
            here = f"{path}/{rest.json_pointer_component(name)}"
            if multiple and isinstance(value, list):
                result[name] = [walk(item, child, f"{here}/{index}") for index, item in enumerate(value)]
            elif not multiple and isinstance(value, dict):
                result[name] = walk(value, child, here)
        return result

    return walk(instance, template, ""), changes


def only_dropped_shadowed_context(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: the result is exactly the removal of shadowed, undeclared context terms."""
    expected, _changes = drop_shadowed_instance_context(before, template)
    for path, was, now in differences(before, after):
        if "/@context/" not in f"{path}" or now is not ABSENT:
            return path or "/"
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


def drop_minted_annotation_id(instance: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Take out of an instance's ``_annotations`` the element-occurrence identifier the server minted there.

    Until cedar-config-library bea2911 (2024-08-27), ``LinkedDataUtil.addElementInstanceIds`` took
    every object holding neither ``@value`` nor ``@id`` for an element occurrence and gave it a new
    ``template-element-instances/`` identifier. ``_annotations`` is such an object once a DataCite DOI
    annotation is attached, so an instance saved then carries an ``@id`` among its annotations. An
    annotation's value must be an object, so both libraries and CEE refuse to read the instance at
    all. The identifier names nothing and was entered by no one; any other ``@id`` is left alone.
    """
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    result = copy.deepcopy(instance)
    annotations = result.get("_annotations")
    if not isinstance(annotations, dict):
        return result, []
    minted = annotations.get("@id")
    if not (isinstance(minted, str) and MINTED_OCCURRENCE.fullmatch(minted)):
        return result, []
    del annotations["@id"]
    return result, [{"path": "/_annotations/@id", "replaced": minted, "wrote": None}]


def only_dropped_minted_annotation_id(before: Any, after: Any) -> Optional[str]:
    for path, was, now in differences(before, after):
        if path != "/_annotations/@id" or not (isinstance(was, str) and MINTED_OCCURRENCE.fullmatch(was)) \
                or now is not ABSENT:
            return path or "/"
    return None


# The creator each artifact's graph node records, keyed by artifact IRI, as its /details answer states
# it. Supplied through --creators: a document that names no creator says nothing the graph does not
# already know, and the graph's answer is the fact rather than an inference from the last modifier.
CREATORS: dict[str, str] = {}


def state_creator_from_graph(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write ``pav:createdBy`` in a document that states none, as the creator its graph node records."""
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    creator = CREATORS.get(artifact.get("@id"))
    if creator is None or artifact.get("pav:createdBy") is not None or not CURRENT_USER_IRI.fullmatch(creator):
        return copy.deepcopy(artifact), []
    result = copy.deepcopy(artifact)
    result["pav:createdBy"] = creator
    return result, [{"path": "/pav:createdBy", "replaced": artifact.get("pav:createdBy"), "wrote": creator}]


# The creation date each artifact's graph node records, keyed by artifact IRI, as its /details answer
# states it. Supplied through --created-dates. A save reads the clock once for the document and again
# for the graph, so about one save in fifty leaves the graph a second later; the search index copies
# the graph. A verbatim write never touches the graph's creation date, so the document moves instead.
CREATED_DATES: dict[str, str] = {}


def is_one_second_later(stated: Any, graph: Any) -> bool:
    """Whether ``graph`` is the same timestamp form as ``stated``, exactly one second later."""
    if not isinstance(stated, str) or not isinstance(graph, str) or len(stated) != len(graph) \
            or stated[19:] != graph[19:]:
        return False
    try:
        delta = datetime.fromisoformat(graph.replace("Z", "+00:00")) - datetime.fromisoformat(stated.replace("Z", "+00:00"))
    except ValueError:
        return False
    return delta.total_seconds() == 1


def state_created_date_from_graph(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write ``pav:createdOn`` as the graph records it, where the graph's is exactly one second later."""
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    graph = CREATED_DATES.get(artifact.get("@id"))
    if not is_one_second_later(artifact.get("pav:createdOn"), graph):
        return copy.deepcopy(artifact), []
    result = copy.deepcopy(artifact)
    result["pav:createdOn"] = graph
    return result, [{"path": "/pav:createdOn", "replaced": artifact.get("pav:createdOn"), "wrote": graph}]


def only_stated_graph_created_date(before: Any, after: Any) -> Optional[str]:
    """The invariant: the one change moves the creation date a second later, to the graph's."""
    if not isinstance(before, dict):
        return "/"
    graph = CREATED_DATES.get(before.get("@id"))
    for path, was, now in differences(before, after):
        if path != "/pav:createdOn" or now != graph or not is_one_second_later(was, now):
            return path or "/"
    return None


# The modification date each artifact's graph node records, keyed by artifact IRI, supplied through
# --modified-dates. The same double clock read left about one save in fifty a second later in the graph.
# A verbatim write sets the graph's modification date from the document, so stating the graph's value in
# the document leaves the graph as it is and brings the two into agreement.
MODIFIED_DATES: dict[str, str] = {}

GRAPH_DATE_TABLES = (("pav:createdOn", CREATED_DATES), ("pav:lastUpdatedOn", MODIFIED_DATES))


def state_dates_from_graph(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write ``pav:createdOn`` and ``pav:lastUpdatedOn`` as the graph records them, each only where the
    graph's is exactly one second later."""
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    result, changes = copy.deepcopy(artifact), []
    for key, table in GRAPH_DATE_TABLES:
        graph = table.get(artifact.get("@id"))
        if is_one_second_later(artifact.get(key), graph):
            result[key] = graph
            changes.append({"path": f"/{key}", "replaced": artifact.get(key), "wrote": graph})
    return result, changes


def only_stated_graph_dates(before: Any, after: Any) -> Optional[str]:
    """The invariant: each change moves one of the two dates a second later, to the graph's."""
    if not isinstance(before, dict):
        return "/"
    tables = {f"/{key}": table for key, table in GRAPH_DATE_TABLES}
    for path, was, now in differences(before, after):
        table = tables.get(path)
        if table is None or now != table.get(before.get("@id")) or not is_one_second_later(was, now):
            return path or "/"
    return None


# The creation and modification provenance each artifact's graph node records, keyed by artifact IRI,
# {artifactId: {"pav:createdOn": ..., "pav:createdBy": ..., "pav:lastUpdatedOn": ..., "oslc:modifiedBy": ...}},
# supplied through --graph-provenance. The server stamps the graph itself and Workspace reads it, while a
# document's four values can carry what a client once wrote: a creation date in another form or years
# away, another creator, or none at all. A verbatim write sets the graph's modification provenance from
# the document and never its creation provenance, so the document takes the graph's values.
GRAPH_PROVENANCE: dict[str, dict[str, str]] = {}
PROVENANCE_KEYS = ("pav:createdOn", "pav:createdBy", "pav:lastUpdatedOn", "oslc:modifiedBy")


def state_provenance_from_graph(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write each provenance value the graph records where the document states another or none."""
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    graph = GRAPH_PROVENANCE.get(artifact.get("@id")) or {}
    result, changes = copy.deepcopy(artifact), []
    for key in PROVENANCE_KEYS:
        value = graph.get(key)
        if isinstance(value, str) and value and artifact.get(key) != value:
            result[key] = value
            changes.append({"path": f"/{key}", "replaced": artifact.get(key), "wrote": value})
    return result, changes


def only_stated_graph_provenance(before: Any, after: Any) -> Optional[str]:
    """The invariant: each change states one of the four provenance values as the graph records it."""
    if not isinstance(before, dict):
        return "/"
    graph = GRAPH_PROVENANCE.get(before.get("@id")) or {}
    for path, _was, now in differences(before, after):
        key = path[1:] if path else ""
        if key not in PROVENANCE_KEYS or not isinstance(now, str) or now != graph.get(key):
            return path or "/"
    return None


def only_stated_graph_creator(before: Any, after: Any) -> Optional[str]:
    """The invariant: the one change states the creator the graph records where none was stated."""
    if not isinstance(before, dict):
        return "/"
    for path, was, now in differences(before, after):
        if path != "/pav:createdBy" or was not in (ABSENT, None) or now != CREATORS.get(before.get("@id")):
            return path or "/"
    return None


def only_dropped_unused_context(before: Any, after: Any, template: Any) -> Optional[str]:
    for path, old, new in differences(before, after):
        context_path, _, encoded = path.rpartition('/')
        if not context_path.endswith('/@context') or new is not ABSENT or not rest.is_absolute_iri(old):
            return path or '/'
        name = encoded.replace('~1', '/').replace('~0', '~')
        scope_path = context_path[:-len('/@context')]
        schema = template if not scope_path else declaration_at(template, scope_path)
        if not isinstance(schema, dict) or name.startswith('@') or ':' in name:
            return path
        declared = schema.get('properties', {}).get('@context', {}).get('properties', {})
        if name in declared:
            return path
        scope = copy.deepcopy(before if not scope_path else value_at(before, scope_path))
        if not isinstance(scope, dict) or not isinstance(scope.get('@context'), dict):
            return path
        scope['@context'].pop(name, None)
        if context_name_used(scope, name):
            return path
    return None


ORCID_IDENTIFIER = r"([0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X])"


def orcid_checksums(identifier: str) -> bool:
    """Whether an ORCID iD's last character is the MOD 11-2 check of the others.

    Checksum: https://support.orcid.org/hc/en-us/articles/360006897674
    This checks format, not registration or ownership.
    """
    digits = identifier.replace("-", "")
    total = 0
    for digit in digits[:-1]:
        total = (total + int(digit)) * 2
    check = (12 - total % 11) % 11
    return digits[-1] == ("X" if check == 10 else str(check))


def normalized_spaced_orcid(value: Any) -> Optional[str]:
    """Remove accidental whitespace around an ORCID iD only when the unchanged iD checksums.

    Pasting an ORCID carries a space, a tab or a line break with it: after the host, before the URL
    or after the iD. Only whitespace goes, and only where it stands outside the iD, so no identifier
    character is altered.
    """
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*https://orcid\.org/\s*" + ORCID_IDENTIFIER + r"\s*", value)
    if not match or not orcid_checksums(match.group(1)):
        return None
    wanted = "https://orcid.org/" + match.group(1)
    return wanted if wanted != value else None


def prefixed_bare_orcid(value: Any) -> Optional[str]:
    """An ORCID iD stored without its host, as the IRI it identifies, when it checksums.

    An IRI field takes an absolute IRI, and the bare iD is not one. ``https://orcid.org/`` is the
    form ORCID itself gives an iD as a link, so prefixing it says only what the iD already says.
    """
    if not isinstance(value, str):
        return None
    match = re.fullmatch(ORCID_IDENTIFIER, value)
    if not match or not orcid_checksums(match.group(1)):
        return None
    return "https://orcid.org/" + match.group(1)


def names_an_orcid_field(path: str) -> bool:
    """Whether the field an instance location holds a value of is named as an ORCID field."""
    names = [segment for segment in path.split("/") if segment and not segment.isdigit()]
    return bool(names) and "orcid" in names[-1].replace("~1", "/").replace("~0", "~").lower()


def prefix_bare_orcid(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a bare ORCID iD in an IRI field named as an ORCID field as its ``https://orcid.org/`` IRI.

    Both guards are needed: the checksum says the text is an ORCID iD's form, and the field's name says
    an ORCID is what the field holds. Neither alone rules out a different identifier of the same shape.
    """
    changes = []

    def visit(value: Any, definition: dict, path: str) -> Any:
        if not isinstance(value, dict) or "@id" not in definition.get("properties", {}) \
                or not names_an_orcid_field(path):
            return value
        wanted = prefixed_bare_orcid(value.get("@id"))
        if wanted is None:
            return value
        changes.append({"path": path + "/@id", "replaced": value["@id"], "wrote": wanted})
        return {**value, "@id": wanted}
    return walk_instance(instance, template, "", visit), changes


def only_prefixed_bare_orcids(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change writes a bare ORCID iD in an ORCID field as its IRI, nothing else."""
    for path, was, now in differences(before, after):
        field = path.rsplit("/", 1)[0]
        definition = declaration_at(template, field)
        if not path.endswith("/@id") or not definition or "@id" not in definition.get("properties", {}) \
                or not names_an_orcid_field(field) or prefixed_bare_orcid(was) is None \
                or prefixed_bare_orcid(was) != now:
            return path
    return None


def normalize_instance_orcid_spacing(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    changes = []
    def visit(value: Any, definition: dict, path: str) -> Any:
        if not isinstance(value, dict) or "@id" not in definition.get("properties", {}):
            return value
        wanted = normalized_spaced_orcid(value.get("@id"))
        if wanted is None:
            return value
        changes.append({"path": path + "/@id", "replaced": value["@id"], "wrote": wanted})
        return {**value, "@id": wanted}
    return walk_instance(instance, template, "", visit), changes


def only_normalized_orcid_spacing(before: Any, after: Any, template: Any) -> Optional[str]:
    for path, was, now in differences(before, after):
        definition = declaration_at(template, path.rsplit("/", 1)[0])
        if not path.endswith("/@id") or not definition \
                or "@id" not in definition.get("properties", {}) \
                or normalized_spaced_orcid(was) is None or normalized_spaced_orcid(was) != now:
            return path
    return None


def blank_field_occurrence(value: Any) -> bool:
    """Whether a field occurrence holds nothing: no value, no identifier, no label."""
    if value in ({}, None):
        return True
    if not isinstance(value, dict):
        return False
    keys = set(value) - {AT_TYPE}
    if keys == {"@value"} and value["@value"] is None:
        return True
    if keys and keys <= {"@id", "rdfs:label", "skos:notation"} and not value.get("@id"):
        return True
    return False


def occurrence_lower_bound(container: Any, name: str) -> int:
    """How many occurrences of this child the container's JSON Schema demands.

    A multi-instance child always states a lower bound, and states the model's default of one when
    it names none, so the bound is never absent in practice; the default is applied here for a
    container that somehow omits it.
    """
    declared = (container or {}).get("properties", {}).get(name)
    if not isinstance(declared, dict):
        return 1
    bound = declared.get("minItems")
    return bound if isinstance(bound, int) and bound >= 0 else 1


def compacted_occurrences(value: list, bound: int) -> Optional[list]:
    """Values in their order, then only as many blank occurrences as the bound requires.

    Returns None when the list already has that shape, so a field needing nothing is not rewritten.
    """
    flags = [blank_field_occurrence(item) for item in value]
    if not any(flags) or all(flags):
        return None
    # A blank that stands after every value moves nothing when it is dropped, so a list already in
    # values-then-blanks order is left exactly as it is.
    if flags.index(True) > max(index for index, blank in enumerate(flags) if not blank):
        return None
    values = [item for item, blank in zip(value, flags) if not blank]
    blanks = [item for item, blank in zip(value, flags) if blank]
    wanted = values + blanks[:max(0, bound - len(values))]
    return None if wanted == value else wanted


def compact_blank_occurrences(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Put a multi-instance field's values first and keep only the blanks its bound requires.

    A multi-instance field renders occurrence by occurrence and an occurrence holding nothing is
    omitted, so a blank standing before a value moves every later value down a place: a list stored
    as ``[blank, "audio disc"]`` comes back as ``["audio disc"]``, and the deployment and the
    representation disagree about which occurrence is which. Nothing rejects either form, so the
    disagreement is silent.

    Reordering settles it. Values keep their order, and enough blanks remain to meet the lower bound
    the field declares, which is the shape a round trip already returns — so the stored list and the
    returned list agree from then on.

    Only a list whose blanks stand before a value is touched. Trailing blanks move nothing and are
    left alone. A list of nothing but blanks is left alone too: it states an occurrence count that
    no value contradicts, and emptying it would be a different decision.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, container: Any, path: str) -> Any:
        if not isinstance(node, dict):
            return node
        result = copy.deepcopy(node)
        for name, child, multiple in container_children(container):
            if name not in result:
                continue
            here = f"{path}/{rest.json_pointer_component(name)}"
            value = result[name]
            if is_element(child):
                if isinstance(value, list):
                    result[name] = [walk(item, child, f"{here}/{index}")
                                    for index, item in enumerate(value)]
                elif isinstance(value, dict):
                    result[name] = walk(value, child, here)
                continue
            if not multiple or not isinstance(value, list):
                continue
            wanted = compacted_occurrences(value, occurrence_lower_bound(container, name))
            if wanted is None:
                continue
            result[name] = wanted
            changes.append({"path": here, "replaced": len(value), "wrote": len(wanted),
                            "keptValues": sum(1 for item in wanted
                                              if not blank_field_occurrence(item))})
        return result

    return walk(instance, template, ""), changes


def only_compacted_blank_occurrences(before: Any, after: Any, template: Any) -> Optional[str]:
    """Every difference lies inside one multi-instance field list rewritten to the shape above.

    A difference is resolved to the list that encloses it, because a reordering that keeps the
    length reports element by element rather than as one whole-list change. That list is then
    re-derived from the stored one — the values it must keep, in their stored order, followed by
    the blanks its bound requires — so a value altered, reordered or dropped fails this, as does
    any change outside such a list.
    """
    for path, _was, _now in differences(before, after):
        parts = path.split("/")
        accounted = False
        for depth in range(len(parts), 1, -1):
            prefix = "/".join(parts[:depth])
            stored = value_at(before, prefix)
            if not isinstance(stored, list):
                continue
            container = declaration_at(template, "/".join(parts[:depth - 1])) \
                if depth > 2 else template
            name = parts[depth - 1]
            if container is None:
                continue
            declared = (container.get("properties") or {}).get(name)
            if not isinstance(declared, dict) or declared.get("type") != "array":
                continue
            wanted = compacted_occurrences(stored, occurrence_lower_bound(container, name))
            if wanted is None or wanted != value_at(after, prefix):
                return path
            accounted = True
            break
        if not accounted:
            return path
    return None


def only_completed_empty_literals(before: Any, after: Any, template: Any) -> Optional[str]:
    for path, was, now in differences(before, after):
        if not path.endswith("/@value") or was is not ABSENT or now is not None:
            return path
        parent = path.rsplit("/", 1)[0]
        previous = value_at(before, parent)
        definition = declaration_at(template, parent)
        allowed = (definition or {}).get("properties", {}).get("@value", {}).get("type")
        if not isinstance(previous, dict) or not set(previous) <= {"@type"} \
                or not (allowed == "null" or isinstance(allowed, list) and "null" in allowed):
            return path
    return None


def drop_superseded_instance_keys(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove an instance key the template no longer declares and whose value it carries elsewhere.

    Both names must map explicitly to the same property IRI and carry identical values.
    Value equality alone cannot establish the history or meaning of a field.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    declared = {name for name, _child, _multiple in container_children(template)}
    result = copy.deepcopy(instance)
    changes: list[dict[str, Any]] = []
    for key, name in superseded_keys(instance, declared).items():
        del result[key]
        changes.append({"path": f"/{rest.json_pointer_component(key)}", "replaced": key,
                        "wrote": None, "supersededBy": name})
        context = result.get("@context")
        if isinstance(context, dict) and key in context:
            del context[key]
    return result, changes


def only_dropped_superseded_keys(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: a key went only where its value stays under a name the template declares."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "/"
    declared = {name for name, _child, _multiple in container_children(template)} \
        if isinstance(template, dict) else set()
    droppable = superseded_keys(before, declared)
    for key in set(before) | set(after):
        here = f"/{rest.json_pointer_component(key)}"
        if key == "@context":
            continue
        if key in before and key not in after:
            if key not in droppable:
                return here
            twin = droppable[key]
            if not json_equal(after.get(twin), before[key]):
                return here          # the value did not in fact survive
            continue
        if (key in before) != (key in after):
            return here
        if not json_equal(before[key], after[key]):
            return here
    old_context = before.get("@context")
    new_context = after.get("@context")
    if isinstance(old_context, dict) and isinstance(new_context, dict):
        expected = {k: v for k, v in old_context.items()
                    if not (k in droppable and k not in after)}
        if not json_equal(new_context, expected):
            return "/@context"
    elif not json_equal(old_context, new_context):
        return "/@context"
    return None
# Confirmed renames, keyed by template IRI then by the key an instance carries. Supplied by the
# operator through --mapping, because nothing in the artifacts says which old name became which new
# one: a rename is a fact about the template's history, and only its owner holds that.
RENAMES: dict[str, dict[str, str]] = {}

# Template children an owner has decided should repeat again, keyed by template IRI then by child name,
# with the lower bound each takes. Supplied through --repeat-children: whether a child repeats is a
# design decision, and nothing in the artifacts makes it.
REPEATED_CHILDREN: dict[str, dict[str, int]] = {}


def repeat_template_child(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Make a template child repeat, as its plan names it, by wrapping its schema in a list.

    A child the template once let repeat and now declares once leaves the instances written before
    holding several occurrences of it, which the template refuses. Where its owner decides the child
    should repeat again, its schema becomes ``{"type": "array", "minItems": n, "items": <schema>}``,
    the form both libraries write for a repeating child. The child's own schema is kept whole.
    Instances holding one occurrence then need it put in a list, which ``wrap-instance-occurrence``
    does, so they are written straight after.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    plan = REPEATED_CHILDREN.get(artifact.get(AT_ID)) or {}
    if not plan:
        return artifact, []
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    for name, minimum in plan.items():
        child = (result.get("properties") or {}).get(name)
        if not isinstance(child, dict) or child.get("type") == "array" or child.get(AT_TYPE) not in (FIELD_AT_TYPE, ELEMENT_AT_TYPE):
            raise TransformRefused(f"{name} is not a child declared once")
        if not isinstance(minimum, int) or minimum < 0:
            raise TransformRefused(f"{name}: minItems must be a nonnegative integer")
        result["properties"][name] = {"type": "array", "minItems": minimum, "items": child}
        changes.append({"path": f"/properties/{rest.json_pointer_component(name)}", "replaced": "a single child",
                        "wrote": f"a list of at least {minimum}"})
    return result, changes


def only_repeated_template_children(before: Any, after: Any) -> Optional[str]:
    """The invariant: the only change is each planned child's schema wrapped in a list, nothing else."""
    plan = REPEATED_CHILDREN.get(before.get(AT_ID)) if isinstance(before, dict) else None
    expected = copy.deepcopy(before)
    for name, minimum in (plan or {}).items():
        child = (before.get("properties") or {}).get(name)
        if not isinstance(child, dict) or child.get("type") == "array":
            return f"/properties/{rest.json_pointer_component(name)}"
        expected["properties"][name] = {"type": "array", "minItems": minimum, "items": child}
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


# Reviewed restructurings of single instances, keyed by instance IRI. A plan names the template the
# instance must name, every entered value that moves and where it goes, every entered value its owner
# agreed to drop, and the element occurrences whose identifiers carry over. Supplied through
# --instance-mapping-plan: which field of a rebuilt template an old value now belongs in is a judgement
# about meaning, and only the template's owner can make it.
INSTANCE_MAPPING_PLANS: dict[str, dict[str, Any]] = {}

# The keys a field's value may carry. A node carrying a @context, or any other key, is an element.
FIELD_VALUE_MEMBERS = frozenset({"@value", "@type", "@id", "@language", "rdfs:label", "skos:notation"})


def is_element_occurrence(node: Any) -> bool:
    return isinstance(node, dict) and ("@context" in node or any(key not in FIELD_VALUE_MEMBERS for key in node))


def holds_entry(value: Any) -> bool:
    """Whether a field value holds anything a person entered."""
    if isinstance(value, dict):
        return any(value.get(key) not in (None, "") for key in ("@value", "@id", "rdfs:label", "skos:notation"))
    return value not in (None, "")


def occurrence_children(node: dict, path: str) -> Iterator[tuple[str, Any]]:
    """An element occurrence's children, with their pointers; at the root, not the instance's own members."""
    for key, value in node.items():
        if key.startswith("@") or key == "_annotations" or (not path and key in INSTANCE_ROOT_MEMBERS):
            continue
        yield f"{path}/{rest.json_pointer_component(key)}", value


def entered_values(node: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    """Every field value holding an entry, at any depth, with its pointer."""
    if isinstance(node, list):
        for index, item in enumerate(node):
            yield from entered_values(item, f"{path}/{index}")
    elif is_element_occurrence(node):
        for here, value in occurrence_children(node, path):
            yield from entered_values(value, here)
    elif holds_entry(node):
        yield path, node


def element_occurrences(node: Any, path: str = "") -> Iterator[tuple[str, dict]]:
    """Every element occurrence below the root, with its pointer."""
    if isinstance(node, list):
        for index, item in enumerate(node):
            yield from element_occurrences(item, f"{path}/{index}")
    elif is_element_occurrence(node):
        if path:
            yield path, node
        for here, value in occurrence_children(node, path):
            yield from element_occurrences(value, here)


def is_fresh_element_id(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(ELEMENT_INSTANCE_BASE) \
        and bool(UUID_PATTERN.match(value[len(ELEMENT_INSTANCE_BASE):]))


def pointer_parent(pointer: str) -> tuple[str, str]:
    """A pointer's parent pointer and its last key, unescaped."""
    parent, _, last = pointer.rpartition("/")
    return parent, last.replace("~1", "/").replace("~0", "~")


def instance_mapping_plan(instance: Any) -> Optional[dict[str, Any]]:
    plan = INSTANCE_MAPPING_PLANS.get(instance.get(AT_ID)) if isinstance(instance, dict) else None
    return plan if isinstance(plan, dict) else None


def unaccounted_entry(instance: Any, plan: dict[str, Any]) -> Optional[str]:
    """The first entered value the plan does not move or drop exactly once, or a pointer it names in vain."""
    entered = dict(entered_values(instance))
    named = [move.get("from") for move in plan.get("moves", [])] + list(plan.get("drop", []))
    if len(set(named)) != len(named):
        return next(pointer for pointer in named if named.count(pointer) > 1)
    for pointer in named:
        if pointer not in entered:
            return pointer
    return next((pointer for pointer in entered if pointer not in named), None)


def restructured_base(instance: dict, template: Any) -> dict:
    """The instance's identity and provenance in its template's current structure, holding nothing.

    Every child the instance carries is set aside, with its ``@context`` entry, and the template's
    children take their place in their empty form, each element occurrence with a fresh identifier.
    The standard terms of the instance's ``@context`` and its ``_annotations`` stay exactly as stored.
    """
    old_children = {pointer_parent(here)[1] for here, _value in occurrence_children(instance, "")}
    base = {key: copy.deepcopy(value) for key, value in instance.items()
            if key in INSTANCE_ROOT_MEMBERS or key in (AT_ID, AT_TYPE, "_annotations")}
    context = instance.get("@context")
    base["@context"] = {key: copy.deepcopy(value) for key, value in context.items()
                        if key not in old_children} if isinstance(context, dict) else {}
    completed, _changes = complete_instance(base, template)
    return completed


def apply_reviewed_instance_mapping(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Rebuild an instance in its template's current structure, placing each value where its plan says.

    A template rebuilt in place leaves the instances written before it in a structure it no longer
    declares, and no rename can carry them across: the new template mints new property IRIs, splits
    one old field into several and drops whole sections. The plan states each move, each value the
    owner agreed to drop, and each old element occurrence that one current occurrence continues, so
    its identifier carries over. It must account for every entered value exactly once. A moved value
    is written exactly as stored, unless the plan states the rewritten form its owner agreed, such as
    an abbreviation spelled out as the option the field now lists.
    """
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    plan = instance_mapping_plan(instance)
    if plan is None:
        return instance, []
    if not isinstance(template, dict) or template.get(AT_ID) != plan.get("template") \
            or instance.get("schema:isBasedOn") != plan.get("template"):
        raise TransformRefused("the plan was reviewed against another template")
    fault = unaccounted_entry(instance, plan)
    if fault is not None:
        raise TransformRefused(f"{fault}: the plan must move or drop every entered value exactly once")
    result = restructured_base(instance, template)
    changes: list[dict[str, Any]] = []
    carried: set[str] = set()
    for pair in plan.get("elements", []):
        old, new = value_at(instance, pair["from"]), value_at(result, pair["to"])
        if not is_element_occurrence(old) or not isinstance(old.get(AT_ID), str) \
                or not is_element_occurrence(new) or pair["to"] in carried:
            raise TransformRefused(f"{pair['from']} -> {pair['to']}: not one element occurrence onto one")
        carried.add(pair["to"])
        new[AT_ID] = old[AT_ID]
        changes.append({"path": f"{pair['to']}/@id", "replaced": f"moved from {pair['from']}", "wrote": old[AT_ID]})
    filled: set[str] = set()
    for move in plan.get("moves", []):
        value = copy.deepcopy(move["write"] if "write" in move else value_at(instance, move["from"]))
        parent_pointer, name = pointer_parent(move["to"])
        parent = value_at(result, parent_pointer)
        current = parent.get(name) if is_element_occurrence(parent) else None
        if isinstance(current, list) and not any(is_element_occurrence(item) for item in current):
            if move["to"] not in filled:
                parent[name] = []
            parent[name].append(value)
        elif isinstance(current, dict) and not is_element_occurrence(current) and move["to"] not in filled:
            parent[name] = value
        else:
            raise TransformRefused(f"{move['to']}: not a field the template declares, or already filled")
        filled.add(move["to"])
        changes.append({"path": move["to"], "replaced": f"moved from {move['from']}", "wrote": value})
    for pointer in plan.get("drop", []):
        changes.append({"path": pointer, "replaced": value_at(instance, pointer), "wrote": None})
    return result, changes


def only_reviewed_instance_mapping(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: the template's empty structure, holding the planned values and nothing else.

    The instance keeps its identity, provenance, annotations and standard terms; each planned
    destination holds exactly the values moved there, in order; no other field holds anything; every
    carried occurrence keeps its old identifier, and every other one has a fresh identifier no old
    occurrence had. With the values and identifiers set aside, what remains is the template's empty
    structure exactly.
    """
    plan = instance_mapping_plan(before)
    if plan is None:
        return next((path or "/" for path, _was, _now in differences(before, after)), None)
    if not isinstance(template, dict) or template.get(AT_ID) != plan.get("template") \
            or before.get("schema:isBasedOn") != plan.get("template"):
        return "/schema:isBasedOn"
    fault = unaccounted_entry(before, plan)
    if fault is not None:
        return fault
    planned: dict[str, list[Any]] = {}
    for move in plan.get("moves", []):
        planned.setdefault(move["to"], []).append(move["write"] if "write" in move else value_at(before, move["from"]))
    for pointer, values in planned.items():
        held = value_at(after, pointer)
        if not (json_equal(held, values) if isinstance(held, list) else len(values) == 1 and json_equal(held, values[0])):
            return pointer
    for pointer, _value in entered_values(after):
        if pointer not in planned and pointer_parent(pointer)[0] not in planned:
            return pointer
    carried = {pair["to"]: value_at(before, pair["from"]) for pair in plan.get("elements", [])}
    old_ids = {node.get(AT_ID) for _pointer, node in element_occurrences(before)}
    seen: set[Any] = set()
    occurrences = dict(element_occurrences(after))
    for pointer in carried:
        if pointer not in occurrences:
            return pointer
    for pointer, node in occurrences.items():
        identifier = node.get(AT_ID)
        if pointer in carried:
            if not is_element_occurrence(carried[pointer]) or identifier != carried[pointer].get(AT_ID):
                return f"{pointer}/@id"
        elif not is_fresh_element_id(identifier) or identifier in old_ids:
            return f"{pointer}/@id"
        if identifier in seen:
            return f"{pointer}/@id"
        seen.add(identifier)
    expected = restructured_base(before, template)
    shaped = copy.deepcopy(after)
    for pointer in planned:
        parent_pointer, name = pointer_parent(pointer)
        parent = value_at(shaped, parent_pointer)
        if not isinstance(parent, dict):
            return pointer
        parent[name] = copy.deepcopy(value_at(expected, pointer))

    def without_element_ids(document: Any) -> Any:
        stripped = copy.deepcopy(document)
        for _pointer, node in list(element_occurrences(stripped)):
            node.pop(AT_ID, None)
        return stripped

    for path, _was, _now in differences(without_element_ids(expected), without_element_ids(shaped)):
        return path or "/"
    return None


# Keys `ModelNodeNames` allows at the top of a schema artifact and not at the top of an instance.
# A template states its version and publication status; an instance of it does not have either, and
# the meta-schema admits no property it does not declare, so one that carries them cannot validate.
# Confined to the two seen in production: `schema:schemaVersion`, `pav:previousVersion` and `_ui`
# are equally schema-only, and would be removed only on the same decision being taken about them.
SCHEMA_ONLY_INSTANCE_KEYS = frozenset({"pav:version", "bibo:status"})


def drop_schema_keys_from_instance(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove artifact-level keys an instance may not carry.

    ``pav:version`` and ``bibo:status`` belong to the artifact that declares a shape, not to one that
    fills it in: a template is drafted and published and versioned, an instance simply is. Where they
    appear on an instance they were copied from the template that made it, and they carry nothing
    about the instance that is true.
    """
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    result = copy.deepcopy(instance)
    changes: list[dict[str, Any]] = []
    # A handful of templates render with these among the properties an instance must carry. Where a
    # template demands one, removing it is what breaks the instance, so the demand wins.
    demanded = template.get("required") if isinstance(template, dict) else None
    demanded = set(demanded) if isinstance(demanded, list) else set()
    for key in SCHEMA_ONLY_INSTANCE_KEYS:
        if key not in result or key in demanded:
            continue
        changes.append({"path": f"/{rest.json_pointer_component(key)}",
                        "replaced": result[key], "wrote": None})
        del result[key]
        context = result.get("@context")
        if isinstance(context, dict) and key in context:
            del context[key]
    return result, changes


def only_dropped_schema_keys(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: only the artifact-level keys went, and nothing else moved."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "/"
    demanded = template.get("required") if isinstance(template, dict) else None
    demanded = set(demanded) if isinstance(demanded, list) else set()
    for key in set(before) | set(after):
        here = f"/{rest.json_pointer_component(key)}"
        if key in before and key not in after:
            if key not in SCHEMA_ONLY_INSTANCE_KEYS or key in demanded:
                return here
            continue
        if key == "@context":
            continue
        if (key in before) != (key in after):
            return here
        if before[key] != after[key] or type(before[key]) is not type(after[key]):
            return here
    old_context = before.get("@context")
    new_context = after.get("@context")
    if isinstance(old_context, dict) and isinstance(new_context, dict):
        expected = {k: v for k, v in old_context.items()
                    if not (k in SCHEMA_ONLY_INSTANCE_KEYS and k not in after)}
        if new_context != expected:
            return "/@context"
    elif old_context != new_context:
        return "/@context"
    return None


def declared_multiplicity(template: Any) -> dict[str, bool]:
    """Whether each declared child holds one value or a list of them."""
    return {name: multiple for name, _child, multiple in container_children(template)}


def chosen_source(instance: Any, sources: list[str]) -> Optional[str]:
    """Which of several old keys mapped to one field supplies the value.

    Exactly one source may carry content. A rename mapping does not authorize choosing
    between competing values, even when those values compare equal.
    """
    populated = [source for source in sources
                 if source in instance and carries_a_value(instance[source])]
    if len(populated) > 1:
        raise TransformRefused("multiple populated rename sources require an explicit value decision: "
                               + ", ".join(populated))
    return populated[0] if populated else None


def path_head(path: str) -> tuple[str, Optional[str]]:
    """Split a mapping path into the key it names here and whatever it names further in.

    A path names the route through the template down to the key being ruled on: every segment but
    the last is a name the template declares, and the last is the key an instance carries there.
    Segments are separated by ``/`` and each is escaped the way a JSON Pointer component is, ``~1``
    for a ``/`` in the name itself and ``~0`` for a ``~``. A path of one segment names a key at the
    top of the instance, which is every mapping written before nesting was supported.
    """
    head, separator, tail = path.partition("/")
    return head.replace("~1", "/").replace("~0", "~"), (tail if separator else None)


def split_mapping(mapping: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Separate a level's own renames from the ones addressed inside one of its children."""
    here: dict[str, Any] = {}
    deeper: dict[str, dict[str, Any]] = {}
    for path, target in mapping.items():
        head, tail = path_head(path)
        if tail is None:
            here[head] = target
        else:
            deeper.setdefault(head, {})[tail] = target
    return here, deeper


def renamed_container(node: Any, definition: Any, mapping: dict[str, Any], path: str,
                      changes: list[dict[str, Any]]) -> Any:
    """Apply one level of a rename mapping to a container instance, then settle its children.

    This level is settled before anything inside it, so a child is reached under the name the
    container declares rather than the one the instance happened to file it under. That is what
    lets a mapping path name the route through the template.
    """
    if not isinstance(node, dict):
        return node
    here, deeper = split_mapping(mapping)
    declarations = {name: (child, multiple) for name, child, multiple in container_children(definition)}
    multiplicity = {name: multiple for name, (_child, multiple) in declarations.items()}
    declared = set(declarations)
    iris = declared_context_iris(definition)
    result = copy.deepcopy(node)

    targets: dict[str, list[str]] = {}
    for old, new in here.items():
        if new is not None:
            targets.setdefault(new, []).append(old)

    # A mapping to null says the key is not to be carried anywhere: the container dropped the field
    # and the operator has decided the value goes with it.
    for old, new in here.items():
        if new is not None or old not in result or old in declared:
            continue
        del result[old]
        changes.append({"path": f"{path}/{rest.json_pointer_component(old)}", "replaced": old,
                        "wrote": None, "discarded": [old]})
        context = result.get("@context")
        if isinstance(context, dict) and old in context:
            del context[old]
    for new, sources in targets.items():
        present = [s for s in sources if s in result]
        if not present or new not in declared or any(s in declared for s in present):
            continue
        if new in result and carries_a_value(result[new]):
            continue                      # the field already holds a value; never overwrite one
        supplier = chosen_source(result, present)
        value = result[supplier] if supplier else result[present[0]]
        if multiplicity.get(new) and not isinstance(value, list):
            value = [value]
        elif not multiplicity.get(new) and isinstance(value, list):
            # A field that used to repeat and now holds one value: a list of nought or one says the
            # same thing either way, so it is unwrapped. A longer one does not, and is refused.
            if len(value) > 1:
                raise TransformRefused(
                    f"{path}/{present[0]} holds {len(value)} values and {new!r} takes one; which "
                    "survives is not this repair's to decide")
            value = value[0] if value else empty_instance_value(declarations[new][0], False)
        for source in present:
            del result[source]
            context = result.get("@context")
            if isinstance(context, dict) and source in context:
                del context[source]
        result[new] = value
        changes.append({"path": f"{path}/{rest.json_pointer_component(present[0])}",
                        "replaced": supplier or present[0], "wrote": new,
                        "discarded": [s for s in present if s != (supplier or present[0])]})
        context = result.get("@context")
        if isinstance(context, dict) and new not in context and new in iris:
            context[new] = iris[new]

    # Now that this level answers to the names the container declares, each child that has renames
    # of its own is settled against its own declaration. Doing it in this order is what lets a path
    # name the route through the template: every segment but the last is a declared name.
    for segment, submapping in deeper.items():
        entry = declarations.get(segment)
        if segment not in result or entry is None or not is_element(entry[0]):
            continue
        child_definition = entry[0]
        child_path = f"{path}/{rest.json_pointer_component(segment)}"
        value = result[segment]
        if isinstance(value, list):
            result[segment] = [renamed_container(item, child_definition, submapping,
                                                 f"{child_path}/{index}", changes)
                               for index, item in enumerate(value)]
        else:
            result[segment] = renamed_container(value, child_definition, submapping, child_path,
                                                changes)
    return result


def rename_instance_keys(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Carry an instance's values over to the names its template now declares.

    A template edited after its instances were written leaves them naming a field the template no
    longer has, and the schema admits no property it does not declare, so the instance stops
    validating however complete it is. The value is not in question — only what it is filed under.

    The mapping is supplied, never inferred: which old name became which new one is a fact about an
    edit nobody recorded, and guessing it would move a value into a field that means something else.
    A key is moved only where the container declares the new name and does not declare the old one.
    A mapping to ``null`` removes the key instead, which is the answer where the field was dropped
    rather than renamed and the value is not wanted.

    A rename reaches inside an element. Renaming an element moves the whole occurrence across, and
    its own children are then answerable to what the new declaration names, so a mapping key can
    address a key inside one. ``DataCite Title/titleLanguage`` names the key ``titleLanguage`` as an
    instance carries it inside the element the template declares as ``DataCite Title``, whether the
    instance reached that element by a rename or was always filed there. Every segment but the last
    is a declared name, so a path reads as the route through the template.

    Two shapes need care. A field the template declares as repeating takes a list, so a single value
    moving into one is wrapped. A field that used to repeat and now holds one value has its list
    unwrapped, but only where the list holds nought or one: a longer one is refused, since which
    element survives is not this repair's to decide. And where several old keys map to one
    field, at most one source may be populated. Competing populated sources are refused.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    based_on = instance.get("schema:isBasedOn")
    mapping = RENAMES.get(based_on) if isinstance(based_on, str) else None
    if not mapping:
        return copy.deepcopy(instance), []
    changes: list[dict[str, Any]] = []
    return renamed_container(instance, template, mapping, "", changes), changes


def occurrence_fault(before: Any, after: Any, definition: Any, submapping: dict[str, Any],
                     path: str) -> Optional[str]:
    """Compare a child's occurrences, allowing only what a sub-mapping accounts for."""
    if isinstance(before, list) and isinstance(after, list):
        if len(before) != len(after):
            return path
        for index, (was, now) in enumerate(zip(before, after)):
            fault = occurrence_fault(was, now, definition, submapping, f"{path}/{index}")
            if fault is not None:
                return fault
        return None
    if submapping and isinstance(before, dict) and isinstance(after, dict):
        return renamed_container_fault(before, after, definition, submapping, path)
    if before != after or type(before) is not type(after):
        return path
    return None


def renamed_container_fault(before: Any, after: Any, definition: Any, mapping: dict[str, Any],
                            path: str) -> Optional[str]:
    """Where one level of the rename did something the mapping does not account for.

    The check follows the transform's own traversal rather than descending everything it finds, so a
    child whose name collides with a JSON Schema keyword is read as the child it is.
    """
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None if before == after and type(before) is type(after) else (path or "/")
    here, deeper = split_mapping(mapping)
    declarations = ({name: (child, multiple) for name, child, multiple in container_children(definition)}
                    if isinstance(definition, dict) else {})
    multiplicity = {name: multiple for name, (_child, multiple) in declarations.items()}
    iris = declared_context_iris(definition) if isinstance(definition, dict) else {}
    targets: dict[str, list[str]] = {}
    for old, new in here.items():
        if new is not None:
            targets.setdefault(new, []).append(old)
    dropped = {old for old, new in here.items()
               if new is None and old in before and old not in after}

    moved: dict[str, list[str]] = {}
    for new, sources in targets.items():
        present = [s for s in sources if s in before]
        if present and all(s not in after for s in present) and new in after:
            moved[new] = present

    # A key that moved carries its supplier's value, settled inside by whatever sub-mapping the
    # supplier's own path names, and wrapped or unwrapped to the arity the target declares.
    for new, present in moved.items():
        if new in before and carries_a_value(before[new]):
            return f"{path}/{rest.json_pointer_component(new)}"
        try:
            supplier = chosen_source(before, present) or present[0]
        except TransformRefused:
            return f"{path}/{rest.json_pointer_component(new)}"
        submapping = deeper.get(new, {})
        child_definition = declarations.get(new, ({}, False))[0]
        expected = before[supplier]
        here_path = f"{path}/{rest.json_pointer_component(new)}"
        value = after[new]
        if multiplicity.get(new) and not isinstance(expected, list):
            if not isinstance(value, list) or len(value) != 1:
                return here_path
            value = value[0]
        elif not multiplicity.get(new) and isinstance(expected, list):
            if len(expected) > 1:
                return here_path
            if not expected:
                continue           # an empty list became the model's shape for absence
            expected = expected[0]
        fault = occurrence_fault(expected, value, child_definition, submapping, here_path)
        if fault is not None:
            return fault

    # A child that stayed where it is may still have been settled inside, and nothing else may move.
    surrendered = {s for sources in moved.values() for s in sources} | dropped
    for key in set(before) | set(after):
        if key == "@context" or key in surrendered or key in moved:
            continue
        here_path = f"{path}/{rest.json_pointer_component(key)}"
        if (key in before) != (key in after):
            return here_path
        submapping = deeper.get(key)
        if submapping:
            child_definition = declarations.get(key, ({}, False))[0]
            fault = occurrence_fault(before[key], after[key], child_definition, submapping, here_path)
            if fault is not None:
                return fault
            continue
        if before[key] != after[key] or type(before[key]) is not type(after[key]):
            return here_path
    old_context = before.get("@context")
    new_context = after.get("@context")
    if isinstance(old_context, dict) and isinstance(new_context, dict):
        expected_context = {k: v for k, v in old_context.items() if k not in surrendered}
        for new in moved:
            if new in iris:
                expected_context.setdefault(new, iris[new])
        if new_context != expected_context:
            return f"{path}/@context"
    elif old_context != new_context:
        return f"{path}/@context"
    return None


def only_renamed_instance_keys(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: the mapped keys went, one of their values survives under the declared name.

    A mapping may explicitly delete a key with null. A many-to-one rename must not discard
    competing populated sources or overwrite a populated destination.
    """
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "/"
    based_on = before.get("schema:isBasedOn")
    mapping = RENAMES.get(based_on) or {}
    fault = renamed_container_fault(before, after, template, mapping, "")
    return fault if fault != "" else "/"


ELEMENT_INSTANCE_BASE = "https://repo.metadatacenter.org/template-element-instances/"
MISSING_CHILD_ERROR = r"^object has missing required properties"


def declared_context_iris(definition: Any) -> dict[str, str]:
    """What property IRI a container says each of its children's ``@context`` entry must equal."""
    properties = definition.get("properties") if isinstance(definition, dict) else None
    context = properties.get("@context") if isinstance(properties, dict) else None
    mapped = context.get("properties") if isinstance(context, dict) else None
    if not isinstance(mapped, dict):
        return {}
    iris = {}
    for name, entry in mapped.items():
        values = entry.get("enum") if isinstance(entry, dict) else None
        if isinstance(values, list) and values and isinstance(values[0], str):
            iris[name] = values[0]
    return iris


def empty_instance_value(definition: Any, multiple: bool, minimum: int = 0) -> Any:
    """What an instance carries for a child it holds no value for.

    The model has a shape for absence and every CEDAR editor writes it: an empty list where a child
    may repeat, ``{"@value": null}`` where the value is a literal, and ``{}`` where it is an IRI,
    since ``@id: null`` is not legal JSON-LD. An element is not empty in the same way — it is a
    container whose own children are each empty — so it is built out rather than left blank.

    A numeric or temporal field carries its datatype even when it carries no value, because CEDAR
    renders both with ``@type`` among the properties the value must have. That is what the model's
    own `EmptyFieldInstances` builds, down to the defaults it falls back on when the field names
    neither: ``xsd:decimal`` for a numeric field, ``xsd:dateTime`` for a temporal one.

    A repeating child carries as many empty occurrences as its declaration demands. A container that
    states ``minItems`` is saying an instance must hold at least that many, and an empty list does
    not satisfy it however empty the field is.
    """
    if multiple:
        return [empty_instance_value(definition, False) for _ in range(max(0, minimum))]
    if is_element(definition):
        return completed_element({}, definition)
    properties = definition.get("properties") if isinstance(definition, dict) else None
    if isinstance(properties, dict) and "@value" in properties:
        empty: dict[str, Any] = {"@value": None}
        if demands_value_type(definition):
            datatype = declared_value_type(definition)
            if datatype is not None:
                empty["@type"] = datatype
        return empty
    return {}


def is_element(definition: Any) -> bool:
    if not isinstance(definition, dict):
        return False
    at_type = definition.get(AT_TYPE)
    return isinstance(at_type, str) and at_type == rest.TEMPLATE_ELEMENT


def completed_element(value: Any, definition: Any) -> Any:
    """An element instance with every declared child present and its own identity stated."""
    node = dict(value) if isinstance(value, dict) else {}
    if not isinstance(node.get("@id"), str):
        node["@id"] = f"{ELEMENT_INSTANCE_BASE}{uuid.uuid4()}"
    iris = declared_context_iris(definition)
    context = dict(node["@context"]) if isinstance(node.get("@context"), dict) else {}
    declarations = definition.get("properties") if isinstance(definition, dict) else {}
    for name, child, multiple in container_children(definition):
        # A static field renders in the form and holds nothing, so it is not a property of an
        # instance and has no empty form to write. The model says so itself: `EmptyFieldInstances`
        # refuses one outright and tells the caller to skip the child before asking.
        if isinstance(child, dict) and child.get(AT_TYPE) == STATIC_AT_TYPE:
            continue
        if name not in node:
            declared = declarations.get(name) if isinstance(declarations, dict) else None
            minimum = declared.get("minItems") if isinstance(declared, dict) else None
            node[name] = empty_instance_value(
                child, multiple, minimum if isinstance(minimum, int) else 0)
        else:
            node[name] = completed_value(node[name], child, multiple)
        if name in iris and name not in context:
            context[name] = iris[name]
    node["@context"] = context
    return node


def completed_value(value: Any, definition: Any, multiple: bool) -> Any:
    """Complete whatever an instance already holds, without touching a value it states.

    A value that is not the shape its definition calls for is left exactly as it stands. Production
    holds element occurrences written as bare strings, and replacing one with a built-out element
    would discard the only content there is: that is a malformed value, which is a different defect
    from an absent one and not this repair's to decide.
    """
    if multiple:
        if not isinstance(value, list):
            return value
        return [completed_value(item, definition, False) for item in value]
    if is_element(definition) and isinstance(value, dict):
        return completed_element(value, definition)
    return value


def complete_instance(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give an instance the shape its template declares, with nothing filled in.

    A CEDAR instance states every field its template declares, carrying the model's shape for absence
    where it holds no value. An instance written before a field was added, or before one was made
    required, simply lacks the key, and the library reads that as a missing required property rather
    than as an empty field. Adding the empty shape says exactly what is true — that there is no value
    — and is what the server itself writes when it completes an instance against its template.

    No value already present is touched, at any depth. An element gains the ``@id`` the model requires
    of it and the ``@context`` entries its own container maps, since an element instance carries both.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    before = json.dumps(instance, sort_keys=True)
    completed = completed_element(instance, template)
    # The instance's own identity is its own, not an element's: never mint one here.
    if isinstance(instance.get("@id"), str):
        completed["@id"] = instance["@id"]
    elif "@id" not in instance:
        completed.pop("@id", None)
    changes: list[dict[str, Any]] = []
    if json.dumps(completed, sort_keys=True) != before:
        for path in added_paths(instance, completed, ""):
            changes.append({"path": path, "replaced": None, "wrote": "empty"})
    return completed, changes


def added_paths(old: Any, new: Any, path: str) -> Iterator[str]:
    """Every place the completion put something where the instance had nothing."""
    if isinstance(old, dict) and isinstance(new, dict):
        for key in new:
            here = f"{path}/{rest.json_pointer_component(key)}"
            if key not in old:
                yield here
            else:
                yield from added_paths(old[key], new[key], here)
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for index, value in enumerate(old):
            yield from added_paths(value, new[index], f"{path}/{index}")


def only_completed_absences(before: Any, after: Any, template: Any) -> Optional[str]:
    """Permit only declared empty children, missing context terms and fresh element identities."""
    def same(old: Any, new: Any, path: str) -> Optional[str]:
        difference = next(differences(old, new, path), None)
        return difference[0] if difference is not None else None

    def empty(value: Any, definition: dict, multiple: bool, minimum: int,
              path: str) -> Optional[str]:
        if multiple:
            if not isinstance(value, list) or len(value) != max(0, minimum):
                return path
            for index, item in enumerate(value):
                fault = empty(item, definition, False, 0, f"{path}/{index}")
                if fault is not None:
                    return fault
            return None
        if is_element(definition):
            return container({}, value, definition, path, False)
        properties = definition.get("properties", {})
        expected = {"@value": None} if "@value" in properties else {}
        if "@value" in properties and demands_value_type(definition):
            datatype = declared_value_type(definition)
            if datatype is not None:
                expected["@type"] = datatype
        return same(expected, value, path)

    def container(old: Any, new: Any, definition: dict, path: str, root: bool) -> Optional[str]:
        if not isinstance(old, dict) or not isinstance(new, dict):
            return same(old, new, path)
        children = {name: (child, multiple) for name, child, multiple in container_children(definition)
                    if child.get(AT_TYPE) != STATIC_AT_TYPE}
        iris = declared_context_iris(definition)
        for name in set(old) | set(new):
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name not in new:
                return here
            if name == "@context":
                previous = old.get(name, {})
                current = new[name]
                if not isinstance(previous, dict) or not isinstance(current, dict):
                    fault = same(previous, current, here)
                else:
                    expected = {**{k: v for k, v in iris.items() if k in children}, **previous}
                    fault = same(expected, current, here)
            elif name not in old:
                if name == "@id" and not root:
                    ident = new[name]
                    fault = None if isinstance(ident, str) and ident.startswith(ELEMENT_INSTANCE_BASE) \
                        and UUID_PATTERN.fullmatch(ident[len(ELEMENT_INSTANCE_BASE):]) else here
                elif name in children:
                    child, multiple = children[name]
                    declaration = definition.get("properties", {}).get(name, {})
                    minimum = declaration.get("minItems", 0)
                    fault = empty(new[name], child, multiple,
                                  minimum if isinstance(minimum, int) else 0, here)
                else:
                    fault = here
            elif name in children and is_element(children[name][0]):
                child, multiple = children[name]
                was, now = old[name], new[name]
                if multiple and isinstance(was, list):
                    if not isinstance(now, list) or len(was) != len(now):
                        return here
                    fault = None
                    for index, (a, b) in enumerate(zip(was, now)):
                        fault = container(a, b, child, f"{here}/{index}", False)
                        if fault is not None:
                            break
                elif not multiple and isinstance(was, dict):
                    fault = container(was, now, child, here, False)
                else:
                    fault = same(was, now, here)
            else:
                fault = same(old[name], new[name], here)
            if fault is not None:
                return fault
        return None

    if not isinstance(template, dict):
        return "/"
    return container(before, after, template, "", True)


def align_instance_context_iris(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Rewrite an instance's ``@context`` property IRIs to the ones its template names.

    An instance's ``@context`` maps its field names to property IRIs, and the template is the authority
    for what those are: the mapping is derived from the template rather than authored on the instance,
    and the instance's own content is its field values. Where the two disagree the instance carries a
    value from before some template edit, and its siblings usually already carry the current one.

    Only a name the template maps is touched, so JSON-LD prefixes and system keys are left alone, and
    only where the template's own value is usable. Element occurrences are walked against the element
    definition they belong to, at every depth.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, container: Any, path: str) -> Any:
        if not isinstance(node, dict):
            return node
        result = copy.deepcopy(node)
        context = result.get("@context")
        if isinstance(context, dict):
            for name, wanted in instance_context_expectations(container).items():
                if name in context and context[name] != wanted:
                    changes.append({
                        "path": f"{path}/@context/{rest.json_pointer_component(name)}",
                        "replaced": context[name], "wrote": wanted, "child": name})
                    context[name] = wanted
        for name, child, multiple, error in rest.direct_schema_children(container):
            if error or child is None or child.get("@type") != ELEMENT_AT_TYPE:
                continue
            value = result.get(name)
            here = f"{path}/{rest.json_pointer_component(name)}"
            if isinstance(value, list):
                result[name] = [walk(item, child, f"{here}/{index}") for index, item in enumerate(value)]
            elif isinstance(value, dict):
                result[name] = walk(value, child, here)
        return result

    return walk(copy.deepcopy(instance), template, ""), changes


def only_aligned_context_iris(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every difference is a mapped ``@context`` value now equal to the template's own.

    Anything the template does not map, and any value that already agreed with it, must be untouched.
    """
    if not isinstance(template, dict):
        return "/"

    def walk(old: Any, new: Any, container: Any, path: str) -> Optional[str]:
        if not isinstance(old, dict):
            return None if type(old) is type(new) and old == new else (path or "/")
        if not isinstance(new, dict):
            return path or "/"
        expected = instance_context_expectations(container) if isinstance(container, dict) else {}
        elements = {}
        if isinstance(container, dict):
            for name, child, _multiple, error in rest.direct_schema_children(container):
                if not error and child is not None and child.get("@type") == ELEMENT_AT_TYPE:
                    elements[name] = child
        for name in set(old) | set(new):
            here = f"{path}/{rest.json_pointer_component(name)}"
            if (name in old) != (name in new):
                return here
            if name == "@context":
                difference = context_difference(old[name], new[name], expected, here)
                if difference is not None:
                    return difference
                continue
            if name in elements:
                difference = walk_children(old[name], new[name], elements[name], here)
                if difference is not None:
                    return difference
                continue
            if type(old[name]) is not type(new[name]) or old[name] != new[name]:
                return here
        return None

    def walk_children(old: Any, new: Any, child: Any, path: str) -> Optional[str]:
        if isinstance(old, list):
            if not isinstance(new, list) or len(old) != len(new):
                return path
            for index, item in enumerate(old):
                difference = walk(item, new[index], child, f"{path}/{index}")
                if difference is not None:
                    return difference
            return None
        return walk(old, new, child, path)

    def context_difference(old: Any, new: Any, expected: dict[str, str], path: str) -> Optional[str]:
        if not isinstance(old, dict) or not isinstance(new, dict) or set(old) != set(new):
            return path
        for name, value in old.items():
            if value == new[name] and type(value) is type(new[name]):
                continue
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name not in expected or new[name] != expected[name]:
                return here
        return None

    return walk(before, after, template, "")


@dataclass(frozen=True)
class Repair:
    name: str
    condition: str
    summary: str
    transform: Callable[..., tuple[Any, list[dict[str, Any]]]]
    invariant: Callable[..., Optional[str]]
    # A repair of an instance may need the template it names, for both halves.
    needs_template: bool = False
    # Some defects are a validator complaint rather than an inventory condition, and are selected by it.
    error_pattern: Optional[str] = None
    # The inventory counts a defect at the root apart from the same defect on a nested definition, so
    # a repair that reaches both is named by more than one condition.
    also_conditions: tuple[str, ...] = ()

    @property
    def conditions(self) -> tuple[str, ...]:
        return (self.condition, *self.also_conditions) if self.condition else self.also_conditions


# --------------------------------------------------------------------------------------------------
# Instance value shapes
#
# An instance value is answerable to the field that declares it, and a handful of defects are simply
# the wrong shape rather than the wrong content: a typed literal with no datatype, one value where
# the template declares a list, a list of one where it declares a value, and the model's form for
# absence written as the other kind's. Each is settled by reading the declaration, so none of them
# needs an owner.
# --------------------------------------------------------------------------------------------------

ABSENT = object()


def differences(before: Any, after: Any, path: str = "") -> Iterator[tuple[str, Any, Any]]:
    """Every place two documents differ, as a pointer and the pair of values.

    An invariant built on this cannot overlook a change: the walk visits the union of both
    documents, so a key added, removed or altered at any depth is reported whether or not the rule
    being checked expected to find anything there.
    """
    if isinstance(before, dict) and isinstance(after, dict):
        for key in set(before) | set(after):
            here = f"{path}/{rest.json_pointer_component(key)}"
            if key not in before or key not in after:
                yield here, before.get(key, ABSENT), after.get(key, ABSENT)
            else:
                yield from differences(before[key], after[key], here)
    elif isinstance(before, list) and isinstance(after, list):
        if len(before) != len(after):
            yield path, before, after
        else:
            for index, (was, now) in enumerate(zip(before, after)):
                yield from differences(was, now, f"{path}/{index}")
    elif before != after or type(before) is not type(after):
        yield path, before, after


def json_equal(before: Any, after: Any) -> bool:
    """JSON equality that does not equate nested booleans and numbers."""
    return next(differences(before, after), None) is None


def fractional_numbers(node: Any, path: str = "") -> Iterator[tuple[str, float]]:
    """Every JSON number written with a fraction or an exponent, as a pointer and the value.

    Python's parser reads exactly those as ``float``, and they are the numbers the server's
    ``USE_BIG_DECIMAL_FOR_FLOATS`` mapper turns into ``BigDecimal``; ``1.0`` is one of them and ``1``
    is not.
    """
    if isinstance(node, float):
        yield path, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from fractional_numbers(value, f"{path}/{rest.json_pointer_component(key)}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from fractional_numbers(value, f"{path}/{index}")


KEYWORD_VALUE_TYPE = "@id"


def drop_keyword_value_types(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Delete ``"@type": "@id"`` from every link and controlled-term value, and say where each was.

    A value's @type names its class. The keyword states that a term's values are IRIs, which is what
    it means in a context, and inside a value it names no class: JSON-LD processing drops it. The
    value keeps its identifier and label, and a value typed with a real class is left as stored.
    """
    removed: list[dict[str, Any]] = []

    def walk(node: Any, path: str, root: bool) -> Any:
        if isinstance(node, dict):
            if not root and rest.is_value_node(node) and node.get(AT_TYPE) == KEYWORD_VALUE_TYPE:
                removed.append({"path": f"{path}/{rest.json_pointer_component(AT_TYPE)}",
                                "replaced": KEYWORD_VALUE_TYPE, "wrote": None})
                return {name: value for name, value in node.items() if name != AT_TYPE}
            return {name: value if name == "@context"
                    else walk(value, f"{path}/{rest.json_pointer_component(name)}", False)
                    for name, value in node.items()}
        if isinstance(node, list):
            return [walk(value, f"{path}/{index}", False) for index, value in enumerate(node)]
        return node

    return walk(copy.deepcopy(artifact), "", True), removed


def only_dropped_keyword_value_types(before: Any, after: Any) -> Optional[str]:
    """The pointer of the first difference that is not a keyword @type leaving a value, or None."""
    for pointer, was, now in differences(before, after):
        steps = pointer.split("/")
        holder = node_at(before, pointer.rsplit("/", 1)[0])
        # A context's term definitions can take the same shape as a value, and are not values.
        if not (steps[-1] == AT_TYPE and was == KEYWORD_VALUE_TYPE and now is ABSENT
                and len(steps) > 2 and "@context" not in steps and rest.is_value_node(holder)):
            return pointer or "/"
    return None


def declaration_at(template: Any, pointer: str) -> Optional[dict]:
    """The declaration governing an instance location, or ``None`` where the path leaves the schema.

    List indices are stepped over, since an occurrence answers to the same declaration as its
    siblings. A segment naming a model keyword ends the walk: below that point the pointer is inside
    a value rather than in the tree of declarations.
    """
    definition = template
    for segment in [s for s in pointer.split("/") if s]:
        name = segment.replace("~1", "/").replace("~0", "~")
        if name.isdigit():
            continue
        if name.startswith("@") or name in RESERVED_INSTANCE_KEYS:
            return None
        found = None
        for child_name, child, _multiple in container_children(definition):
            if child_name == name:
                found = child
                break
        if found is None:
            return None
        definition = found
    return definition if isinstance(definition, dict) else None


# Keys an instance carries that belong to the artifact rather than to a declared field.
RESERVED_INSTANCE_KEYS = frozenset({
    "@context", "@id", "@type", "@value", "schema:isBasedOn", "schema:name", "schema:description",
    "pav:createdOn", "pav:createdBy", "pav:lastUpdatedOn", "oslc:modifiedBy", "pav:derivedFrom",
    "_annotations", "rdfs:label",
})

# What a field's own declaration says an instance value's `@type` must be. The model's defaults are
# `EmptyFieldInstances` in cedar-artifact-library: a numeric field with no `numberType` is
# `xsd:decimal`, a temporal field with no `temporalType` is `xsd:dateTime`.
NUMERIC_DEFAULT_TYPE = "xsd:decimal"
TEMPORAL_DEFAULT_TYPE = "xsd:dateTime"


def declared_value_type(definition: Any) -> Optional[str]:
    """The datatype an instance value must state, where its field pins one.

    Only numeric and temporal fields carry one. CEDAR renders both with `@type` in the field's own
    `required` array, so an instance that omits it does not validate however empty the field is.
    """
    if not isinstance(definition, dict):
        return None
    input_type = (definition.get("_ui") or {}).get("inputType")
    constraints = definition.get("_valueConstraints") or {}
    if input_type == "numeric":
        value = constraints.get("numberType")
        return value if isinstance(value, str) and value else NUMERIC_DEFAULT_TYPE
    if input_type == "temporal":
        value = constraints.get("temporalType")
        return value if isinstance(value, str) and value else TEMPORAL_DEFAULT_TYPE
    return None


def demands_value_type(definition: Any) -> bool:
    """Whether the field's rendered schema lists ``@type`` among the properties it requires."""
    required = definition.get("required") if isinstance(definition, dict) else None
    return isinstance(required, list) and "@type" in required


def value_type_demanded(definition: Any, value: Any) -> bool:
    """Whether an instance value must state a datatype, by the field's schema or by the validator.

    The schema demands one where it lists ``@type`` as required. The validator demands one as well
    wherever the field names its ``temporalType`` or ``numberType`` and the value holds something,
    because it compares the stated type with the declared one, and an absent type matches nothing.
    """
    if demands_value_type(definition):
        return True
    if not isinstance(definition, dict) or not isinstance(value, dict):
        return False
    constraints = definition.get("_valueConstraints") or {}
    named = constraints.get("temporalType") or constraints.get("numberType")
    held = value.get("@value")
    return isinstance(named, str) and bool(named) and held is not None and held != ""


def instance_field_children(container: Any) -> Iterator[tuple[str, dict, bool]]:
    """The children a container declares that hold a value rather than another container."""
    for name, child, multiple in container_children(container):
        if not is_element(child):
            yield name, child, multiple


def walk_instance(node: Any, container: Any, path: str,
                  visit) -> Any:
    """Rebuild an instance, letting ``visit`` settle each declared field value it holds.

    ``visit`` is handed one occurrence with the declaration that governs it and returns what should
    stand there. Element occurrences are walked against the element they belong to, so the rule
    reaches every depth, and a child the instance does not carry is left absent: putting one there
    is completion's job, not this walk's.
    """
    if not isinstance(node, dict):
        return node
    result = copy.deepcopy(node)
    for name, child, multiple in container_children(container):
        if name not in result:
            continue
        here = f"{path}/{rest.json_pointer_component(name)}"
        value = result[name]
        if is_element(child):
            if isinstance(value, list):
                result[name] = [walk_instance(item, child, f"{here}/{index}", visit)
                                for index, item in enumerate(value)]
            elif isinstance(value, dict):
                result[name] = walk_instance(value, child, here, visit)
            continue
        if isinstance(value, list):
            result[name] = [visit(item, child, f"{here}/{index}") for index, item in enumerate(value)]
        else:
            result[name] = visit(value, child, here)
    return result


def stamp_instance_value_type(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give a typed literal the datatype its field declares.

    A numeric or temporal field renders with ``@type`` among the properties its instance value must
    carry, and CEDAR's own editor writes the datatype the field declares — ``xsd:decimal`` for a
    numeric field that names none, ``xsd:dateTime`` for a temporal one. A value written before that
    was enforced states only ``@value``, and the library reads it as a missing required property
    however complete the field is.

    Only an absent ``@type`` is written, and only where it is demanded: by the field's schema, or by
    the validator for a field that names its datatype and a value that holds something. One already
    stated is left alone even where it disagrees with the declaration: that is a value someone chose,
    and narrowing it is ``restamp-declared-value-type``'s to decide.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        wanted = declared_value_type(definition)
        if wanted is None or not value_type_demanded(definition, value):
            return value
        if not isinstance(value, dict) or "@type" in value:
            return value
        settled = dict(value)
        settled["@type"] = wanted
        changes.append({"path": f"{path}/@type", "replaced": None, "wrote": wanted})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_stamped_value_types(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change is an absent ``@type`` gaining the datatype its field declares."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if not path.endswith("/@type") or was is not ABSENT:
            return path or "/"
        definition, _where = declaration_for_value(template, path)
        if definition is None or not value_type_demanded(definition, value_at(after, path[:-len("/@type")])):
            return path
        if now != declared_value_type(definition) or not isinstance(now, str):
            return path
    return None



def stamp_empty_value_type(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give an empty numeric or temporal value the datatype its field declares.

    The model writes an empty value of such a field with its datatype, as
    ``{"@value": null, "@type": "xsd:dateTime"}``, and every template the library writes lists
    ``@type`` among the properties the value must carry. A template stored before that rule may
    require only ``@value``, and an empty value written against it states no datatype. The instance
    is valid against the stored template and turns invalid the first time the template is saved
    again.

    Only an absent ``@type`` on a value whose ``@value`` is null is written. A value that holds
    something is ``stamp-instance-value-type``'s, since a datatype there says what the value means.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        wanted = declared_value_type(definition)
        if wanted is None or not is_empty_untyped_literal(value):
            return value
        changes.append({"path": f"{path}/@type", "replaced": None, "wrote": wanted})
        return {**value, "@type": wanted}

    return walk_instance(instance, template, "", visit), changes


def is_empty_untyped_literal(value: Any) -> bool:
    """Whether a value is the empty literal ``{"@value": null}`` with no datatype stated."""
    return isinstance(value, dict) and "@value" in value and value["@value"] is None and "@type" not in value


def only_stamped_empty_value_types(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change is an empty value's absent ``@type`` gaining its declared datatype."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if not path.endswith("/@type") or was is not ABSENT:
            return path or "/"
        definition, _where = declaration_for_value(template, path)
        if not is_empty_untyped_literal(value_at(before, path[:-len("/@type")])):
            return path
        if not isinstance(now, str) or now != declared_value_type(definition):
            return path
    return None

# The order each template's slash dates are written in, "day-first" or "month-first", keyed by
# template IRI. Supplied through --date-orders, never inferred here: one date such as 03/04/2019 cannot
# say which order it was written in, and the table is built from every unambiguous date the template's
# instances hold, admitting a template only where they all agree.
DATE_ORDERS: dict[str, str] = {}

MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september",
          "october", "november", "december")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def month_number(word: str) -> Optional[int]:
    """The month a word names, written whole or shortened to at least its first three letters."""
    word = word.lower().rstrip(".")
    if len(word) < 3:
        return None
    for number, name in enumerate(MONTHS, 1):
        if name.startswith(word):
            return number
    return None


def date_spelled_as_iso(text: str, order: Optional[str] = None) -> Optional[str]:
    """The ISO date a stored spelling names, or None where it names none, or none unambiguously.

    The spellings read are an ISO date missing its zero padding, an ISO date-time at midnight, a date
    with its month written as a word, and a numeric date with slashes, dots or hyphens. A numeric date
    is read only when its parts settle which is the day: one of them exceeds 12, or ``order`` says
    which order the template writes them in. Anything else, and anything naming no calendar day, is
    left for an owner to answer.
    """
    s = text.strip()
    year = month = day = None
    if match := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s):
        year, month, day = (int(part) for part in match.groups())
    elif match := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})[T ]00:00(?::00(?:\.0+)?)?(?:Z|[+-]\d{2}:?\d{2})?", s):
        year, month, day = (int(part) for part in match.groups())
    elif match := re.fullmatch(r"(\d{1,2})([/.-])(\d{1,2})\2(\d{4})", s):
        first, second, year = int(match.group(1)), int(match.group(3)), int(match.group(4))
        if first > 12 >= second or (first <= 12 and second <= 12 and order == "day-first"):
            day, month = first, second
        elif second > 12 >= first or (first <= 12 and second <= 12 and order == "month-first"):
            month, day = first, second
    elif match := re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+\.?),?\s+(\d{4})", s):
        day, month, year = int(match.group(1)), month_number(match.group(2)), int(match.group(3))
    elif match := re.fullmatch(r"([A-Za-z]+\.?)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", s):
        month, day, year = month_number(match.group(1)), int(match.group(2)), int(match.group(3))
    if year is None or month is None or day is None:
        return None
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return None


def write_date_as_iso(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a date-valued field's spelling of a date as the ISO date it names.

    A field declaring ``xsd:date`` holds an ISO date, and the validator refuses every other spelling
    of one. Instances written before that was enforced hold dates the way people write them. Where
    the spelling settles the date, the ISO form says exactly what the stored one did; where it does
    not, the value stays as it is.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    order = DATE_ORDERS.get(instance.get("schema:isBasedOn"))
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if declared_value_type(definition) != "xsd:date" or not isinstance(value, dict):
            return value
        held = value.get("@value")
        if not isinstance(held, str):
            return value
        written = date_spelled_as_iso(held, order)
        if written is None or written == held:
            return value
        settled = dict(value)
        settled["@value"] = written
        changes.append({"path": f"{path}/@value", "replaced": held, "wrote": written})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_dates_written_as_iso(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change is a date-valued field's spelling replaced by the date it names."""
    if not isinstance(template, dict) or not isinstance(before, dict):
        return "/"
    order = DATE_ORDERS.get(before.get("schema:isBasedOn"))
    for path, was, now in differences(before, after):
        if not path.endswith("/@value") or not isinstance(was, str):
            return path or "/"
        definition, _where = declaration_for_value(template, path)
        if declared_value_type(definition) != "xsd:date" or now != date_spelled_as_iso(was, order):
            return path
    return None


# A stated datatype the declared one replaces, and what the value must be for the replacement to say
# nothing new. Only a narrowing is listed: a date-time field's value that is a plain date, and a
# decimal that is a whole number or a number of the declared kind.
RESTAMPABLE = {
    ("xsd:dateTime", "xsd:date"): lambda value: value is None or (
        isinstance(value, str) and bool(ISO_DATE.fullmatch(value)) and date_spelled_as_iso(value) == value),
    ("xsd:decimal", "xsd:int"): lambda value: value is None or (
        isinstance(value, str) and bool(re.fullmatch(r"-?\d{1,9}", value))),
    ("xsd:decimal", "xsd:long"): lambda value: value is None or (
        isinstance(value, str) and bool(re.fullmatch(r"-?\d{1,18}", value))),
    ("xsd:decimal", "xsd:float"): lambda value: value is None or (
        isinstance(value, str) and bool(re.fullmatch(r"-?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?", value))),
    ("xsd:decimal", "xsd:double"): lambda value: value is None or (
        isinstance(value, str) and bool(re.fullmatch(r"-?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?", value))),
}


def restamp_declared_value_type(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Replace a stated datatype with the one the field declares, where the value already is one.

    ``stamp-instance-value-type`` writes a datatype only where none is stated, because a stated one is
    a value someone chose. This repair speaks for the cases where that choice is a wider type than the
    field's and the value is already of the narrower one: a plain date stamped ``xsd:dateTime`` in a
    field declaring ``xsd:date``, a whole number stamped ``xsd:decimal`` in one declaring ``xsd:int``.
    Restamping changes what the value claims to be, never what it is.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        wanted = declared_value_type(definition)
        if wanted is None or not isinstance(value, dict):
            return value
        stated = value.get("@type")
        fits = RESTAMPABLE.get((stated, wanted))
        if fits is None or not fits(value.get("@value")):
            return value
        settled = dict(value)
        settled["@type"] = wanted
        changes.append({"path": f"{path}/@type", "replaced": stated, "wrote": wanted})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_restamped_value_types(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change is a listed widening narrowed to the declared type, value unchanged."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if not path.endswith("/@type"):
            return path or "/"
        definition, _where = declaration_for_value(template, path)
        fits = RESTAMPABLE.get((was, now))
        if fits is None or now != declared_value_type(definition) \
                or not fits((value_at(after, path[:-len("/@type")]) or {}).get("@value")):
            return path
    return None


def orcid_checksum_holds(identifier: str) -> bool:
    """Whether a bare ORCID's last character is the ISO 7064 MOD 11-2 check of the rest."""
    digits = identifier.replace("-", "")
    total = 0
    for character in digits[:-1]:
        total = (total + int(character)) * 2
    check = (12 - total % 11) % 11
    return digits[-1] == ("X" if check == 10 else str(check))


def link_written_as_iri(text: str) -> Optional[str]:
    """The IRI a link field's bare identifier or address names, where its form settles which.

    Four forms are read, and each has exactly one IRI: an ORCID whose check digit holds, a web address
    beginning ``www.``, a DOI, and an e-mail address. Anything else is left for an owner.
    """
    s = text.strip()
    if re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", s):
        written = f"https://orcid.org/{s}" if orcid_checksum_holds(s) else None
    elif re.fullmatch(r"www\.[^\s<>\"{}|\\^`]+", s):
        written = f"https://{s}"
    elif re.fullmatch(r"10\.\d{4,9}/[^\s<>\"{}|\\^`]+", s):
        written = f"https://doi.org/{s}"
    elif re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", s):
        written = f"mailto:{s}"
    else:
        written = None
    return written if written is not None and rest.is_absolute_iri(written) else None


def is_link_field(definition: Any) -> bool:
    return isinstance(definition, dict) and (definition.get("_ui") or {}).get("inputType") == "link"


def write_link_as_iri(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a link field's bare ORCID, DOI, ``www.`` address or e-mail address as the IRI it names.

    A link field holds an absolute IRI, and these are the forms people paste instead. Each names one
    IRI, so writing it changes the spelling and not the reference. A value that is already an absolute
    IRI, or is any other text, is left alone.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not is_link_field(definition) or not isinstance(value, dict):
            return value
        held = value.get("@id")
        if not isinstance(held, str) or rest.is_absolute_iri(held):
            return value
        written = link_written_as_iri(held)
        if written is None:
            return value
        settled = dict(value)
        settled["@id"] = written
        changes.append({"path": f"{path}/@id", "replaced": held, "wrote": written})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_links_written_as_iris(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change is a link field's bare identifier replaced by the IRI it names."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if not path.endswith("/@id") or not isinstance(was, str) or rest.is_absolute_iri(was):
            return path or "/"
        definition, _where = declaration_for_value(template, path)
        if not is_link_field(definition) or now != link_written_as_iri(was):
            return path
    return None


# Words people write in a field to say it has no value. Matched whole, ignoring case and surrounding
# space. "none" counts only in a date: in a number it can mean zero.
PLACEHOLDER_WORDS = frozenset({
    "na", "n/a", "n.a.", "nd", "n.d.", "unknown", "unk", "not known", "not applicable", "not available",
    "not provided", "not collected", "missing", "tbd", "null", "nan", "-", "--", "?",
})
DATE_PLACEHOLDER_WORDS = PLACEHOLDER_WORDS | {"none"}


def is_placeholder(text: Any, definition: Any) -> bool:
    if not isinstance(text, str):
        return False
    words = DATE_PLACEHOLDER_WORDS if (definition.get("_ui") or {}).get("inputType") == "temporal" \
        else PLACEHOLDER_WORDS
    return text.strip().lower() in words


def empty_placeholder_value(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a placeholder word in a date, number or link field as the empty value it stands for.

    "NA" in a date field is not a date, and it is not text the field can hold: it says the field has
    no value, which the model already has a form for. A date or number keeps its ``@type`` and takes a
    null ``@value``; a link loses its ``@id``, since an empty IRI is written by leaving it out. Only
    the listed words are read this way.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or not isinstance(definition, dict):
            return value
        if declared_value_type(definition) is not None and is_placeholder(value.get("@value"), definition):
            settled = dict(value)
            settled["@value"] = None
            changes.append({"path": f"{path}/@value", "replaced": value["@value"], "wrote": None})
            return settled
        if is_link_field(definition) and is_placeholder(value.get("@id"), definition):
            settled = {key: inner for key, inner in value.items() if key != "@id"}
            changes.append({"path": f"{path}/@id", "replaced": value["@id"], "wrote": None})
            return settled
        return value

    return walk_instance(instance, template, "", visit), changes


def only_emptied_placeholders(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change empties a listed placeholder word in a date, number or link field."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        definition, _where = declaration_for_value(template, path)
        if not isinstance(definition, dict) or not is_placeholder(was, definition):
            return path or "/"
        if path.endswith("/@value") and declared_value_type(definition) is not None and now is None:
            continue
        if path.endswith("/@id") and is_link_field(definition) and now is ABSENT:
            continue
        return path
    return None


# Templates whose instances an import filled with the names of the DataCite locations it read from,
# keyed by template IRI. Supplied through --placeholder-templates, never inferred: a value that looks
# like such a name is a placeholder only where the import that wrote it is known to have left them.
PLACEHOLDER_TEMPLATES: set[str] = set()

# The name a DataCite-to-CEDAR import wrote where a record had no value: the JSON location it read
# from, flattened with underscores, as in data_attributes_relatedIdentifiers_0_resourceTypeGeneral.
IMPORT_PLACEHOLDER = re.compile(r"data_attributes_[A-Za-z0-9_]+")
PLACEHOLDER_KEYS = ("@value", "@id", "rdfs:label")


def is_import_placeholder(text: Any) -> bool:
    return isinstance(text, str) and bool(IMPORT_PLACEHOLDER.fullmatch(text))


def emptied_of_placeholders(value: dict, definition: Any) -> dict:
    """A field value with every import placeholder it holds written as the field's empty value.

    A literal field keeps its ``@value`` key and its ``@type``, as ``{"@value": null}``; an IRI field
    loses each key that held a placeholder, so an IRI field holding nothing but placeholders is ``{}``.
    """
    settled = dict(value)
    for key in PLACEHOLDER_KEYS:
        if not is_import_placeholder(settled.get(key)):
            continue
        if key == "@value" and holds_a_literal(definition):
            settled[key] = None
        else:
            del settled[key]
    return settled


def empty_import_placeholders(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write every unfilled import placeholder in a listed template's instances as an empty value.

    An import that converted DataCite records into instances wrote, wherever a record had no value,
    the name of the location it read from. The name says nothing about the dataset: it is the same
    in every instance, and it is not a value any field was meant to hold. The model has a form for a
    field with no value, and that form is what the import should have written.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    if instance.get("schema:isBasedOn") not in PLACEHOLDER_TEMPLATES:
        return copy.deepcopy(instance), []
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or not any(is_import_placeholder(value.get(key)) for key in PLACEHOLDER_KEYS):
            return value
        settled = emptied_of_placeholders(value, definition)
        for key in PLACEHOLDER_KEYS:
            if is_import_placeholder(value.get(key)):
                changes.append({"path": f"{path}/{key}", "replaced": value[key], "wrote": settled.get(key)})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_emptied_import_placeholders(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change empties an import placeholder in a listed template's instance."""
    if not isinstance(template, dict) or not isinstance(before, dict):
        return "/"
    listed = before.get("schema:isBasedOn") in PLACEHOLDER_TEMPLATES
    for path, was, now in differences(before, after):
        key = path.rsplit("/", 1)[-1]
        if not listed or key not in PLACEHOLDER_KEYS or not is_import_placeholder(was):
            return path or "/"
        definition, _where = declaration_for_value(template, path)
        if definition is None or is_element(definition):
            return path
        literal = key == "@value" and holds_a_literal(definition)
        if (literal and now is not None) or (not literal and now is not ABSENT):
            return path
    return None


def label_required_and_nullable(definition: Any) -> bool:
    if not isinstance(definition, dict):
        return False
    required = definition.get("required")
    declared = (definition.get("properties") or {}).get("rdfs:label")
    kinds = declared.get("type") if isinstance(declared, dict) else None
    kinds = [kinds] if isinstance(kinds, str) else kinds
    return isinstance(required, list) and "rdfs:label" in required and isinstance(kinds, list) and "null" in kinds


def complete_required_label(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """State ``"rdfs:label": null`` in a literal value whose field requires the key and admits null.

    Some fields list ``rdfs:label`` among the keys every value must carry, and admit null for it. A
    value written without the key says it has no label; null is how the field asks for that to be
    said, so stating it changes nothing the value claims.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or "rdfs:label" in value or not label_required_and_nullable(definition):
            return value
        settled = dict(value)
        settled["rdfs:label"] = None
        changes.append({"path": f"{path}/rdfs:label", "replaced": None, "wrote": None})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_completed_required_labels(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change adds a null label a field requires and admits."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if not path.endswith("/rdfs:label") or was is not ABSENT or now is not None:
            return path or "/"
        definition, _where = declaration_for_value(template, path)
        if not label_required_and_nullable(definition):
            return path
    return None



def literal_field(definition: Any) -> bool:
    """Whether a field schema gives its value a ``@value`` and no ``@id``, which is to say a literal."""
    properties = definition.get("properties") if isinstance(definition, dict) else None
    return isinstance(properties, dict) and "@value" in properties and "@id" not in properties


def mixed_field(definition: Any) -> bool:
    """Whether a field schema declares both ``@value`` and ``@id``, so that nothing says which it holds."""
    properties = definition.get("properties") if isinstance(definition, dict) else None
    return isinstance(properties, dict) and "@value" in properties and "@id" in properties


def drop_label_demand(artifact: Any, applies: Callable[[Any], bool]) -> tuple[Any, list[dict[str, Any]]]:
    """Take ``rdfs:label`` out of the ``required`` of every field schema ``applies`` picks.

    A list left empty goes altogether, since JSON Schema draft 4 admits no empty ``required``.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {}
        for name, value in node.items():
            here = f"{path}/{rest.json_pointer_component(name)}"
            if name == REQUIRED_KEY and applies(node) and isinstance(value, list) and "rdfs:label" in value:
                wanted = [key for key in value if key != "rdfs:label"]
                changes.append({"path": here, "replaced": list(value), "wrote": wanted or None})
                if wanted:
                    result[name] = wanted
                continue
            result[name] = walk(value, here)
        return result

    return walk(artifact, ""), changes


def only_dropped_label_demands(before: Any, after: Any, applies: Callable[[Any], bool]) -> Optional[str]:
    """The invariant: every change is a picked field's ``required`` losing ``rdfs:label``, and only that."""
    for path, was, now in differences(before, after):
        if not path.endswith(f"/{REQUIRED_KEY}") or not isinstance(was, list) or "rdfs:label" not in was:
            return path or "/"
        if not applies(value_at(before, path[: -len(f"/{REQUIRED_KEY}")])):
            return path
        wanted = [key for key in was if key != "rdfs:label"]
        # A list left empty goes altogether, so the only removal is of a list holding the label alone.
        if (now is ABSENT) != (not wanted) or (now is not ABSENT and now != wanted):
            return path
    return None


def drop_literal_label_demand(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Take ``rdfs:label`` out of the keys a literal field's value must carry.

    A literal value has no label. Templates of 2017 listed ``rdfs:label`` among the keys every value
    of a text or number field must carry anyway, and no writer produces one: an instance satisfies
    the demand only by holding the label as null, which ``complete-required-label`` stated, and a
    save through either library's model drops it again. The property stays declared, as both
    libraries declare it; only the demand goes. Every change relaxes a field, so nothing that
    validates today stops doing so.
    """
    return drop_label_demand(artifact, literal_field)


def only_dropped_literal_label_demands(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is a literal field's ``required`` losing ``rdfs:label`` and nothing else."""
    return only_dropped_label_demands(before, after, literal_field)


def drop_mixed_field_label_demand(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Take ``rdfs:label`` out of the keys a field declaring both ``@value`` and ``@id`` demands.

    Such a field says neither which shape its value takes nor what either library would write for
    it, so ``canonicalise-iri-field-required`` leaves it alone. Its demand on a label is the same
    2017 demand as a literal field's, though, and it goes the same way; any other demand stays.
    """
    return drop_label_demand(artifact, mixed_field)


def only_dropped_mixed_field_label_demands(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is a mixed field's ``required`` losing ``rdfs:label`` and nothing else."""
    return only_dropped_label_demands(before, after, mixed_field)


def drop_iri_label_demand(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove the ``required`` of an IRI field that demands ``rdfs:label``.

    An unanswered IRI field is ``{}``, and a list demanding a label refuses it, as does one demanding
    ``@id`` beside the label. Both libraries write no ``required`` for an IRI field, so the list goes
    altogether, as ``canonicalise-iri-field-required`` would remove it; this rule reaches only the
    lists that demand a label.
    """
    stripped, changes = canonicalise_iri_field_required(artifact)
    kept = [change for change in changes if "rdfs:label" in (change.get("replaced") or [])]
    if len(kept) == len(changes):
        return stripped, changes
    undone = {change["path"] for change in changes} - {change["path"] for change in kept}

    def restore(node: Any, original: Any, path: str) -> Any:
        if isinstance(node, list):
            return [restore(item, original[index], f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {name: restore(value, original[name], f"{path}/{rest.json_pointer_component(name)}")
                  for name, value in node.items()}
        here = f"{path}/{REQUIRED_KEY}"
        if here in undone:
            result = {name: (result[name] if name in result else original[name]) for name in original}
        return result

    return restore(stripped, artifact, ""), kept


def only_dropped_iri_label_demands(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change removes an IRI field's ``required`` that demanded ``rdfs:label``."""
    fault = only_canonicalised_iri_field_required(before, after)
    if fault is not None:
        return fault
    for path, was, _now in differences(before, after):
        if "rdfs:label" not in was:
            return path
    return None


def drop_null_literal_label(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove a null ``rdfs:label`` from a literal value whose field does not demand one.

    The label is there only because a template demanded it of a literal, which has none, and
    ``complete-required-label`` stated it as null to satisfy the demand. Once
    ``drop-literal-label-demand`` has lifted the demand from the template, the null says nothing, and
    a value without it is the one every writer produces. A label holding text is left alone: that is
    something somebody wrote.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not (isinstance(value, dict) and "rdfs:label" in value and value["rdfs:label"] is None
                and "@id" not in value and literal_field(definition)
                and "rdfs:label" not in (definition.get(REQUIRED_KEY) or [])):
            return value
        settled = {key: item for key, item in value.items() if key != "rdfs:label"}
        changes.append({"path": f"{path}/rdfs:label", "replaced": None, "wrote": None})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_dropped_null_literal_labels(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change removes a null label from a literal value its field does not ask one of."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if not path.endswith("/rdfs:label") or was is not None or now is not ABSENT:
            return path or "/"
        definition, _where = declaration_for_value(template, path)
        if not literal_field(definition) or "rdfs:label" in (definition.get(REQUIRED_KEY) or []):
            return path
    return None

def drop_null_iri(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Take a null or empty ``@id`` out of a value in a field that holds an IRI.

    ``@id: null`` is not JSON-LD, and an IRI field is empty when its value states no ``@id`` at all.
    ``settle-instance-empty-shape`` settles a value holding nothing else; this repair also reaches one
    that carries a class beside it as ``@type``, which stays exactly as it is.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or holds_a_literal(definition) or "@id" not in value \
                or value["@id"] not in (None, ""):
            return value
        settled = {key: inner for key, inner in value.items() if key != "@id"}
        changes.append({"path": f"{path}/@id", "replaced": value["@id"], "wrote": None})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_dropped_null_iris(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change removes a null or empty ``@id`` from an IRI field's value."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if not path.endswith("/@id") or was not in (None, "") or now is not ABSENT:
            return path or "/"
        definition, _where = declaration_for_value(template, path)
        if definition is None or is_element(definition) or holds_a_literal(definition):
            return path
    return None


def drop_term_field_text(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Empty a term field whose value is typed text rather than a term, writing ``{}``.

    A field that once held text and now holds terms keeps the text entered before the change, and
    the field's schema admits only ``@id`` and a label. The text names no term, and resolving it would
    mean choosing one for the owner, so the value is emptied instead. It deletes what someone entered,
    which is why it runs only with ``--allow-value-deletion`` and an explicit ``--only-ids`` scope; a
    value holding anything beside its text is left alone.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or holds_a_literal(definition) or set(value) != {"@value"}:
            return value
        text = value["@value"]
        if not isinstance(text, str) or not text.strip():
            return value
        changes.append({"path": path, "replaced": value, "wrote": {}})
        return {}

    return walk_instance(instance, template, "", visit), changes


def only_dropped_term_field_text(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: the result is exactly the emptying of term fields holding only text."""
    expected, _changes = drop_term_field_text(before, template)
    for path, was, now in differences(before, after):
        if not path.endswith("/@value") or not isinstance(was, str) or now is not ABSENT:
            return path or "/"
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


def enumerated_classes(schema: Any) -> set[str]:
    """Every class a ``@type`` schema enumerates, in its string or its list form."""
    found: set[str] = set()
    if isinstance(schema, dict):
        found.update(value for value in schema.get("enum") or [] if isinstance(value, str))
        found |= enumerated_classes(schema.get("items"))
        for alternative in schema.get("oneOf") or []:
            found |= enumerated_classes(alternative)
    return found


def drop_unlisted_term_class(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Take out of a term value a ``@type`` naming a class its field's schema does not list.

    A 2016 or 2017 template enumerates in its schema the class a chosen term's ``@type`` must name.
    A template whose constraint later moved elsewhere can keep enumerating the old class, so a term
    chosen under the new constraint is refused for the class it records. Where the schema does not
    require ``@type``, removing it settles the value while keeping the term itself. It deletes what
    the editor recorded, so it runs only with ``--allow-value-deletion`` and an explicit ``--only-ids``
    scope.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or holds_a_literal(definition) or "@type" not in value:
            return value
        allowed = enumerated_classes((definition.get("properties") or {}).get("@type"))
        if not allowed or "@type" in (definition.get("required") or []):
            return value
        stated = value["@type"] if isinstance(value["@type"], list) else [value["@type"]]
        if all(item in allowed for item in stated):
            return value
        changes.append({"path": f"{path}/@type", "replaced": value["@type"], "wrote": None})
        return {key: inner for key, inner in value.items() if key != "@type"}

    return walk_instance(instance, template, "", visit), changes


def only_dropped_unlisted_term_classes(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: the result is exactly the removal of unlisted term classes."""
    expected, _changes = drop_unlisted_term_class(before, template)
    for path, _was, now in differences(before, after):
        if not path.endswith("/@type") or now is not ABSENT:
            return path or "/"
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


DATATYPE_PREFIXES = ("http://www.w3.org/2001/XMLSchema#", "xsd:")


def is_stamped_class_list(stated: Any) -> bool:
    """Whether a value's ``@type`` is a list of two or more classes, none of them a datatype."""
    return isinstance(stated, list) and len(stated) > 1 and all(
        isinstance(item, str) and rest.is_absolute_iri(item) and not item.startswith(DATATYPE_PREFIXES)
        for item in stated)


def drop_stamped_class_list(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Take out of a field value the list of classes the 2017 editor stamped as its ``@type``.

    Early in 2017 a template author could type a field with ontology classes, and the template editor
    then wrote every one of them into the ``@type`` of each value it saved. A value takes one ``@type``
    in the model, so both libraries and CEE refuse the instance whole. The classes say what the
    template said about the field rather than anything chosen for this value, and the template keeps
    whatever it still lists. A single ``@type``, or a list naming a datatype, is left alone. The
    removal still deletes what the editor wrote, so it runs only with ``--allow-value-deletion`` and
    an explicit ``--only-ids`` scope.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or not is_stamped_class_list(value.get("@type")):
            return value
        changes.append({"path": f"{path}/@type", "replaced": value["@type"], "wrote": None})
        return {key: inner for key, inner in value.items() if key != "@type"}

    return walk_instance(instance, template, "", visit), changes


def only_dropped_stamped_class_lists(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: the result is exactly the removal of stamped class lists."""
    expected, _changes = drop_stamped_class_list(before, template)
    for path, was, now in differences(before, after):
        if not path.endswith("/@type") or not is_stamped_class_list(was) or now is not ABSENT:
            return path or "/"
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")


def is_calendar_date(text: Any) -> bool:
    if not isinstance(text, str) or not DATE_ONLY.fullmatch(text):
        return False
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def write_date_at_midnight(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a date entered without a time, in a field declared ``xsd:dateTime``, as that day's midnight UTC.

    A dateTime field refuses a bare date, and the owner who entered one gave no time. Midnight UTC is
    an assumption rather than a reading of the value, which is why the repair runs only with
    ``--allow-assumed-time`` and an explicit ``--only-ids`` scope. The date itself is kept, the owner
    can correct the time once the instance opens, and ``Z`` is the spelling CEDAR's own editor writes.
    Any other spelling is left for ``write-date-as-iso`` or an owner.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        declared = (definition.get("_valueConstraints") or {}).get("temporalType") if isinstance(definition, dict) else None
        if declared != "xsd:dateTime" or not holds_a_literal(definition) or not isinstance(value, dict) \
                or not is_calendar_date(value.get("@value")) or value.get("@type") not in (None, "xsd:date", "xsd:dateTime"):
            return value
        written = dict(value, **{"@value": value["@value"] + "T00:00:00Z", "@type": "xsd:dateTime"})
        changes.append({"path": path, "replaced": value, "wrote": written})
        return written

    return walk_instance(instance, template, "", visit), changes


def only_wrote_dates_at_midnight(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: the result is exactly the midnight spelling of bare dates in dateTime fields."""
    expected, _changes = write_date_at_midnight(before, template)
    for path, _was, _now in differences(before, after):
        if not path.endswith(("/@value", "/@type")):
            return path or "/"
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


def drop_text_beside_term(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Take out of a term value a typed ``@value`` that differs from the label of the term chosen.

    A term field's schema admits ``@id`` and a label and no ``@value``. A value holding all three says
    two things, the term and a text, and only one can stay. Keeping the term keeps what the field is for;
    the text is deleted, so the repair runs only with ``--allow-value-deletion`` and an explicit
    ``--only-ids`` scope. A text equal to the label, or an empty one, is ``settle-instance-iri-value``'s.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or holds_a_literal(definition) or not rest.is_absolute_iri(value.get("@id")):
            return value
        text = value.get("@value")
        if not isinstance(text, str) or not text.strip() or text == value.get("rdfs:label"):
            return value
        changes.append({"path": f"{path}/@value", "replaced": text, "wrote": None})
        return {key: inner for key, inner in value.items() if key != "@value"}

    return walk_instance(instance, template, "", visit), changes


def only_dropped_text_beside_terms(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: the result is exactly the removal of texts standing beside chosen terms."""
    expected, _changes = drop_text_beside_term(before, template)
    for path, was, now in differences(before, after):
        if not path.endswith("/@value") or not isinstance(was, str) or now is not ABSENT:
            return path or "/"
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


def encode_link_spaces(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write the spaces inside a link field's address as ``%20``, the form an IRI spells them in.

    An IRI cannot hold a space, so an address pasted with one is refused although it names a page; a
    browser following it sends ``%20``. Spaces at either end are dropped and those inside are encoded,
    and only where the result is an absolute IRI. Nothing else in the address changes.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(definition, dict) or (definition.get("_ui") or {}).get("inputType") != "link" \
                or not isinstance(value, dict) or not isinstance(value.get("@id"), str):
            return value
        address = value["@id"]
        encoded = address.strip(" ").replace(" ", "%20")
        if " " not in address or rest.is_absolute_iri(address) or not rest.is_absolute_iri(encoded):
            return value
        changes.append({"path": f"{path}/@id", "replaced": address, "wrote": encoded})
        return dict(value, **{"@id": encoded})

    return walk_instance(instance, template, "", visit), changes


def only_encoded_link_spaces(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change writes a link's spaces as ``%20`` and nothing else."""
    for path, was, now in differences(before, after):
        if not path.endswith("/@id") or not isinstance(was, str) or now != was.strip(" ").replace(" ", "%20"):
            return path or "/"
    expected, _changes = encode_link_spaces(before, template)
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


def cut_at_quotation_mark(address: Any) -> Optional[str]:
    """The address before the first quotation mark, when that much is an absolute IRI on its own."""
    if not isinstance(address, str) or '"' not in address:
        return None
    head = address.split('"', 1)[0]
    return head if rest.is_absolute_iri(head) else None


def cut_link_at_quotation_mark(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Cut a link field's address at a quotation mark that ends a URL pasted with a sentence after it.

    An IRI cannot hold a quotation mark, so an address carrying one is refused. Copying a URL out of
    prose takes its closing quotation mark and the words after it along, and the address before the
    mark is the URL itself. The words after it are deleted, so the repair applies only under
    ``--allow-value-deletion`` with an explicit ``--only-ids`` scope, after a person has looked at the
    text and agreed to the cut.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(definition, dict) or (definition.get("_ui") or {}).get("inputType") != "link" \
                or not isinstance(value, dict):
            return value
        cut = cut_at_quotation_mark(value.get("@id"))
        if cut is None:
            return value
        changes.append({"path": f"{path}/@id", "replaced": value["@id"], "wrote": cut})
        return dict(value, **{"@id": cut})

    return walk_instance(instance, template, "", visit), changes


def only_cut_links(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change cuts a link's address at its first quotation mark, nothing else."""
    for path, was, now in differences(before, after):
        if not path.endswith("/@id") or cut_at_quotation_mark(was) is None or now != cut_at_quotation_mark(was):
            return path or "/"
    expected, _changes = cut_link_at_quotation_mark(before, template)
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


def joined_link_parts(value: Any) -> Optional[list[str]]:
    """The addresses a link value joins with semicolons, when it holds nothing but such a list."""
    if not isinstance(value, dict) or set(value) != {"@id"} or not isinstance(value["@id"], str) \
            or ";" not in value["@id"]:
        return None
    parts = [part.strip() for part in value["@id"].split(";")]
    return parts if len(parts) > 1 and all(re.match(r"https?://", part) for part in parts) else None


def is_link_field(definition: Any) -> bool:
    return isinstance(definition, dict) and (definition.get("_ui") or {}).get("inputType") == "link"


def split_joined_links(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give each address a repeating link field's entry joins with semicolons an entry of its own.

    A person entering several links into one entry of a field that repeats wrote them as one text,
    which no IRI can be. Each address takes its own entry, where the joined one stood and in the
    order written. Only an entry holding nothing but the joined text is split, and only where every
    part starts as an address does, so nothing is lost and nothing is guessed. A field that takes a
    single link is left alone: which of its addresses it keeps is a person's choice, which
    ``choose-reviewed-joined-link`` applies.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, container: Any, path: str) -> Any:
        if not isinstance(node, dict):
            return node
        result = copy.deepcopy(node)
        for name, child, multiple in container_children(container):
            if name not in result:
                continue
            here = f"{path}/{rest.json_pointer_component(name)}"
            value = result[name]
            if is_element(child):
                result[name] = [walk(item, child, f"{here}/{index}") for index, item in enumerate(value)] \
                    if isinstance(value, list) else walk(value, child, here)
            elif multiple and is_link_field(child) and isinstance(value, list):
                entries = []
                for index, entry in enumerate(value):
                    parts = joined_link_parts(entry)
                    if parts is None:
                        entries.append(entry)
                        continue
                    entries.extend({"@id": part} for part in parts)
                    changes.append({"path": f"{here}/{index}", "replaced": entry["@id"], "wrote": parts})
                result[name] = entries
        return result

    return walk(instance, template, ""), changes


def only_split_joined_links(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: the only change is joined link entries replaced by one entry per address."""
    for path, _was, _now in differences(before, after):
        definition = declaration_at(template, path)
        if not is_link_field(definition) or not isinstance(value_at(before, path), list):
            return path or "/"
    expected, _changes = split_joined_links(before, template)
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


# Reviewed choices among the addresses a single link field joins with semicolons, keyed by instance IRI
# then by the field's pointer, each naming the address to keep exactly as it is stored. Supplied
# through --joined-link-choices: which of two links a field meant is a person's judgement.
JOINED_LINK_CHOICES: dict[str, dict[str, str]] = {}


def choose_reviewed_joined_link(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Keep the one address a reviewed choice names in a single link field that joins several.

    A field that takes one link cannot hold two, and splitting it would invent an entry the template
    does not have. The plan names the address to keep, which must be one of the joined parts exactly
    as stored, and the others are deleted, so the repair applies only under ``--allow-value-deletion``
    with an explicit ``--only-ids`` scope.
    """
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    plan = JOINED_LINK_CHOICES.get(instance.get(AT_ID)) or {}
    if not plan:
        return instance, []
    result = copy.deepcopy(instance)
    changes: list[dict[str, Any]] = []
    for pointer, keep in plan.items():
        value = value_at(result, pointer)
        parts = joined_link_parts(value)
        if not is_link_field(declaration_at(template, pointer)) or parts is None or keep not in parts:
            raise TransformRefused(f"{pointer}: not a link field joining addresses, one of them {keep!r}")
        changes.append({"path": f"{pointer}/@id", "replaced": value["@id"], "wrote": keep})
        value["@id"] = keep
    return result, changes


def only_chosen_joined_links(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: each planned field keeps exactly its chosen address, and nothing else changes."""
    plan = JOINED_LINK_CHOICES.get(before.get(AT_ID)) if isinstance(before, dict) else None
    for path, was, now in differences(before, after):
        field = path[:-len("/@id")] if path.endswith("/@id") else None
        keep = (plan or {}).get(field) if field is not None else None
        parts = joined_link_parts({"@id": was}) if isinstance(was, str) else None
        if keep is None or parts is None or keep not in parts or now != keep:
            return path or "/"
    return None


def drop_null_instance_type(instance: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove an instance's root ``@type`` stated as null, which says no type and is not JSON-LD."""
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    if "@type" not in instance or instance["@type"] is not None:
        return copy.deepcopy(instance), []
    result = {key: value for key, value in copy.deepcopy(instance).items() if key != "@type"}
    return result, [{"path": "/@type", "replaced": None, "wrote": None}]


def only_dropped_null_instance_type(before: Any, after: Any) -> Optional[str]:
    for path, was, now in differences(before, after):
        if path != "/@type" or was is not None or now is not ABSENT:
            return path or "/"
    return None


# An identifier CEDAR mints for an element occurrence when an instance is saved, which says nothing
# anyone entered.
MINTED_OCCURRENCE = re.compile(r"https?://repo\.metadatacenter\.(?:org|net)/template-element-instances/[^/\s]+")


def holds_nothing_entered(value: Any) -> bool:
    """Whether a value holds nothing a person entered: only empty values, types, mappings and minted ids."""
    if value is None or value == "" or value == [] or value == {}:
        return True
    if isinstance(value, list):
        return all(holds_nothing_entered(item) for item in value)
    if not isinstance(value, dict):
        return False
    for key, inner in value.items():
        if key in ("@context", "@type"):
            continue
        if key == "@id":
            if inner in (None, "") or (isinstance(inner, str) and MINTED_OCCURRENCE.fullmatch(inner)):
                continue
            return False
        if not holds_nothing_entered(inner):
            return False
    return True


def drop_unfilled_undeclared_keys(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove, at every depth, a key its container does not declare and that holds nothing entered.

    ``drop-empty-undeclared-instance-keys`` reaches only the top level, and only a value that is
    explicitly empty. An instance written against an earlier version of its template also keeps the
    children the template has since dropped inside its elements, often as whole element occurrences
    whose only content is the identifier CEDAR minted and empty fields. Such a key, and the mapping
    its container's ``@context`` holds for it, is removed; a key holding anything a person entered is
    left for an owner, or for ``drop-undeclared-keys`` once one has decided.
    """
    return drop_undeclared(instance, template, keep_entered=True)


def drop_undeclared_keys(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove, at every depth, every key its container does not declare, whatever it holds.

    This deletes values someone entered under a name the template no longer has. It exists for a
    decision that they are not wanted, and it is applied only with ``--allow-value-deletion`` and an
    explicit ``--only-ids`` scope; the pre-image the tool saves before every write keeps them.
    """
    return drop_undeclared(instance, template, keep_entered=False)


def drop_undeclared(instance: Any, template: Any, keep_entered: bool) -> tuple[Any, list[dict[str, Any]]]:
    if not isinstance(instance, dict) or not isinstance(template, dict):
        raise TransformRefused("instance and template must be objects")
    changes: list[dict[str, Any]] = []

    def visit(node: Any, container: Any, path: str) -> Any:
        if isinstance(node, list):
            return [visit(item, container, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict) or not isinstance(container, dict):
            return node
        result = copy.deepcopy(node)
        children = {name: child for name, child, _multiple in container_children(container)}
        declared = set((container.get("properties") or {}))
        referenced = {name for value in node.values() if isinstance(value, list)
                      for name in value if isinstance(name, str)}
        for key, value in node.items():
            if key in children:
                if is_element(children[key]):
                    result[key] = visit(value, children[key], f"{path}/{rest.json_pointer_component(key)}")
                continue
            if key in declared or key in referenced or key.startswith("@") or ":" in key \
                    or key in RESERVED_INSTANCE_KEYS or (keep_entered and not holds_nothing_entered(value)):
                continue
            del result[key]
            changes.append({"path": f"{path}/{rest.json_pointer_component(key)}", "replaced": value, "wrote": None})
            context = result.get("@context")
            if isinstance(context, dict) and key in context:
                changes.append({"path": f"{path}/@context/{rest.json_pointer_component(key)}",
                                "replaced": context[key], "wrote": None})
                del context[key]
        return result

    return visit(instance, template, ""), changes


def only_dropped_unfilled_undeclared_keys(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change removes an undeclared, unfilled key or its own context mapping."""
    return only_dropped_undeclared(before, after, template, keep_entered=True)


def only_dropped_undeclared_keys(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change removes an undeclared key or its own context mapping."""
    return only_dropped_undeclared(before, after, template, keep_entered=False)


def only_dropped_undeclared(before: Any, after: Any, template: Any, keep_entered: bool) -> Optional[str]:
    if not isinstance(template, dict):
        return "/"
    removed: set[str] = set()
    for path, was, now in differences(before, after):
        if now is not ABSENT:
            return path or "/"
        head, _sep, key = path.rpartition("/")
        if head.endswith("/@context") or head == "/@context":
            continue
        container_path = head
        container = declaration_at(template, container_path) if container_path else template
        if not isinstance(container, dict) or key.replace("~1", "/").replace("~0", "~") in (container.get("properties") or {}):
            return path
        if keep_entered and not holds_nothing_entered(was):
            return path
        if key.startswith("@") or ":" in key or key.replace("~1", "/").replace("~0", "~") in RESERVED_INSTANCE_KEYS:
            return path
        removed.add(path)
    for path, was, now in differences(before, after):
        head, _sep, key = path.rpartition("/")
        if (head.endswith("/@context") or head == "/@context") and \
                f"{head[:-len('/@context')]}/{key}" not in removed:
            return path
    return None


CHOICE_INPUT_TYPES = ("list", "radio", "checkbox")
LEGACY_CHOICE_VALUE_TYPE = ["array", "null"]
CHOICE_VALUE_TYPE = ["string", "null"]


def is_legacy_choice_field(node: Any) -> bool:
    if not isinstance(node, dict) or not isinstance(node.get("_ui"), dict) \
            or node["_ui"].get("inputType") not in CHOICE_INPUT_TYPES:
        return False
    declared = (node.get("properties") or {}).get("@value")
    return isinstance(declared, dict) and declared.get("type") == LEGACY_CHOICE_VALUE_TYPE


def type_choice_value_as_text(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Type a choice field's ``@value`` as the text or null every other choice field declares.

    Radio, list and checkbox fields written in 2016 and 2017 type ``@value`` as a list or null. Every
    later choice field, some 45,000 of them, types it as a string or null, and so does the model: the
    readers read a chosen value as text. An instance of the older shape is therefore either refused
    by the schema, holding the text, or by the reader, holding a list. Typing the value as text makes
    the template agree with the model and with the instances that state their choice as text.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {key: walk(value, f"{path}/{rest.json_pointer_component(key)}") for key, value in node.items()}
        if is_legacy_choice_field(node):
            result["properties"] = dict(result["properties"])
            result["properties"]["@value"] = dict(result["properties"]["@value"], type=list(CHOICE_VALUE_TYPE))
            changes.append({"path": f"{path}/properties/@value/type", "replaced": LEGACY_CHOICE_VALUE_TYPE,
                            "wrote": CHOICE_VALUE_TYPE})
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_typed_choice_values_as_text(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change retypes a legacy choice field's ``@value`` from list to text."""
    suffix = "/properties/@value/type/0"
    for path, was, now in differences(before, after):
        if not path.endswith(suffix) or was != "array" or now != "string":
            return path or "/"
        field_path = path[:-len(suffix)]
        if not is_legacy_choice_field(value_at(before, field_path)) \
                or ((value_at(after, field_path) or {}).get("properties") or {}).get("@value", {}).get("type") != CHOICE_VALUE_TYPE:
            return path
    return None


# The modifier each artifact's graph node records, keyed by artifact IRI, as its /details answer
# states it. Supplied through --modifier-forms, read from a dry run's records: restating a document's
# modifier is right only where the graph already holds that same user in the current form.
MODIFIER_FORMS: dict[str, str] = {}
LEGACY_USER = re.compile(r"https://repo\.metadatacenter\.net/users/([^/\s]+)")
CURRENT_USER_IRI = re.compile(r"https://metadatacenter\.org/users/[^/\s]+")
CURRENT_USER = "https://metadatacenter.org/users/{}"


def current_form_of(modifier: Any) -> Optional[str]:
    match = LEGACY_USER.fullmatch(modifier) if isinstance(modifier, str) else None
    return CURRENT_USER.format(match.group(1)) if match else None


def restate_modifier_in_current_form(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a document's ``oslc:modifiedBy`` in the current user-IRI form its graph node already holds.

    Users were once identified under ``https://repo.metadatacenter.net/users/``; they are identified
    under ``https://metadatacenter.org/users/`` now, and the graph that Workspace reads states the
    current form even where a document still states the old one. A verbatim write copies the
    document's modifier into the graph, so such a document cannot be repaired without moving the graph
    back to the old form. Restating the document's modifier as the one the graph holds, for the same
    user, makes the two agree. Only an artifact listed in ``MODIFIER_FORMS`` is changed, and only to
    the value listed for it.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    stated = artifact.get("oslc:modifiedBy")
    current = current_form_of(stated)
    if current is None or MODIFIER_FORMS.get(artifact.get("@id")) != current:
        return copy.deepcopy(artifact), []
    result = copy.deepcopy(artifact)
    result["oslc:modifiedBy"] = current
    return result, [{"path": "/oslc:modifiedBy", "replaced": stated, "wrote": current}]


def only_restated_modifier(before: Any, after: Any) -> Optional[str]:
    """The invariant: the one change is the modifier, to its current form, as the graph holds it."""
    if not isinstance(before, dict):
        return "/"
    for path, was, now in differences(before, after):
        if path != "/oslc:modifiedBy" or now != current_form_of(was) or MODIFIER_FORMS.get(before.get("@id")) != now:
            return path or "/"
    return None


TERM_NOTATION = {"type": ["string", "null"]}


def is_term_field_without_notation(node: Any) -> bool:
    """A controlled-term field whose value schema names ``@id`` and a label but no ``skos:notation``."""
    if not isinstance(node, dict) or not isinstance(node.get("_ui"), dict):
        return False
    constraints = node.get("_valueConstraints") or {}
    properties = node.get("properties")
    return isinstance(properties, dict) and "@id" in properties and "rdfs:label" in properties \
        and "skos:notation" not in properties and any(constraints.get(k) for k in TERM_CONSTRAINT_KEYS)


def allow_term_notation(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Let a controlled-term field's value carry the term's ``skos:notation``, as the model writes it.

    Both libraries render a controlled-term field's value schema with ``skos:notation``, text or null,
    beside ``@id`` and ``rdfs:label``. Templates written before that, 2018's caDSR ones among them, name
    no notation, and since the value schema admits nothing undeclared, an instance carrying the code of
    the term it chose is refused. Declaring the notation only widens what a value may carry.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {key: walk(value, f"{path}/{rest.json_pointer_component(key)}") for key, value in node.items()}
        if is_term_field_without_notation(node):
            result["properties"] = dict(result["properties"], **{"skos:notation": dict(TERM_NOTATION)})
            changes.append({"path": f"{path}/properties/skos:notation", "replaced": None, "wrote": TERM_NOTATION})
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_allowed_term_notations(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change declares ``skos:notation`` in a controlled-term field lacking it."""
    for path, was, now in differences(before, after):
        if not path.endswith("/properties/skos:notation") or was is not ABSENT or now != TERM_NOTATION:
            return path or "/"
        if not is_term_field_without_notation(value_at(before, path[:-len("/properties/skos:notation")])):
            return path
    return None


def is_iri_field_without_notation(node: Any) -> bool:
    """An IRI field whose value schema names ``@id`` and a label but no ``skos:notation``.

    A link, an external identifier or a controlled term: any field whose value is an IRI, which is a
    field declaring ``@id`` and no ``@value``.
    """
    if not isinstance(node, dict) or node.get(AT_TYPE) != FIELD_AT_TYPE or not isinstance(node.get("_ui"), dict):
        return False
    properties = node.get("properties")
    return isinstance(properties, dict) and "@id" in properties and "@value" not in properties \
        and "rdfs:label" in properties and "skos:notation" not in properties


def allow_iri_notation(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Let any IRI field's value carry ``skos:notation``, as both libraries write every IRI field.

    ``allow-term-notation`` reaches controlled-term fields alone. Both libraries' strict writers give a
    link and an external-identifier field the same value schema, ``skos:notation`` included, so a
    template written before that, or by the library's FEBRUARY_2024 writer, refuses an instance whose
    value carries a notation. Declaring it only widens what a value may carry.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {key: walk(value, f"{path}/{rest.json_pointer_component(key)}") for key, value in node.items()}
        if is_iri_field_without_notation(node):
            result["properties"] = dict(result["properties"], **{"skos:notation": dict(TERM_NOTATION)})
            changes.append({"path": f"{path}/properties/skos:notation", "replaced": None, "wrote": TERM_NOTATION})
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_allowed_iri_notations(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change declares ``skos:notation`` in an IRI field lacking it."""
    for path, was, now in differences(before, after):
        if not path.endswith("/properties/skos:notation") or was is not ABSENT or now != TERM_NOTATION:
            return path or "/"
        if not is_iri_field_without_notation(value_at(before, path[:-len("/properties/skos:notation")])):
            return path
    return None


# The required lists an optional IRI field's value schema states in production, sorted. Any other list
# is refused rather than removed, so an owner sees it.
BLANK_IRI_DEMANDS = (["@id"], ["@id", "rdfs:label"])


def is_optional_iri_field_demanding_a_value(node: Any) -> bool:
    """An optional IRI field whose value schema requires ``@id``, so the blank value ``{}`` is refused.

    An IRI field declares ``@id`` and no ``@value``: a link or a controlled term. It is optional when its
    ``requiredValue`` is false.
    """
    if not isinstance(node, dict) or node.get(AT_TYPE) != FIELD_AT_TYPE:
        return False
    properties = node.get("properties")
    constraints = node.get("_valueConstraints")
    required = node.get("required")
    return isinstance(properties, dict) and "@id" in properties and "@value" not in properties \
        and isinstance(constraints, dict) and constraints.get("requiredValue") is False \
        and isinstance(required, list) and "@id" in required


def allow_blank_optional_iri(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Let an optional IRI field be left blank, by removing its value schema's ``required`` list.

    Artifacts written from 2016 to 2019, and a bulk import of elements and fields in August 2022, give a
    link or controlled-term field a value schema that requires ``@id``, and sometimes ``rdfs:label``,
    whether or not the field is optional. A blank field holds
    ``{}`` in an instance, which that schema refuses, so a form cannot be saved until every such
    optional field is filled. Neither library's writer gives an IRI field's value schema a ``required``
    list. Removing it from an optional field only widens what an instance may hold; a required field
    keeps its list.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {key: walk(value, f"{path}/{rest.json_pointer_component(key)}") for key, value in node.items()}
        if is_optional_iri_field_demanding_a_value(node):
            if sorted(node["required"]) not in BLANK_IRI_DEMANDS:
                raise TransformRefused(f"{path or '/'}: an optional IRI field requires {node['required']}")
            del result["required"]
            changes.append({"path": f"{path}/required", "replaced": copy.deepcopy(node["required"]), "wrote": None})
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_allowed_blank_optional_iris(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change removes the ``required`` list of an optional IRI field demanding ``@id``."""
    for path, was, now in differences(before, after):
        if not path.endswith("/required") or now is not ABSENT or not isinstance(was, list) \
                or sorted(was) not in BLANK_IRI_DEMANDS:
            return path or "/"
        if not is_optional_iri_field_demanding_a_value(value_at(before, path[:-len("/required")])):
            return path
    return None


# What a template's or element's @context schema says of entries it does not name: an attribute-value
# child adds an entry per attribute its instance holds, so a container with one admits further IRIs and
# a container without one admits none. Both libraries' writers render exactly these two forms.
OPEN_CONTEXT = {"type": "string", "format": "uri"}


def has_attribute_value_child(container: Any) -> bool:
    return any((child.get("_ui") or {}).get("inputType") == "attribute-value"
               for _name, child, _multiple in container_children(container))


def settle_context_openness(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Make each container's ``@context`` admit further IRIs exactly when it has an attribute-value child.

    A template or element that once held an attribute-value field and lost it keeps an ``@context``
    open to entries no child can now add, and one that gained a field the other way keeps it closed.
    The validator accepts either, but the strict TypeScript reader compares the schema with the one its
    writer renders from the children and refuses the artifact. Only the two canonical forms are
    exchanged; any other ``additionalProperties`` is left for an owner.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []

    def settle(container: dict, path: str) -> None:
        context = (container.get("properties") or {}).get("@context")
        if isinstance(context, dict) and "additionalProperties" in context:
            stated = context["additionalProperties"]
            wanted = copy.deepcopy(OPEN_CONTEXT) if has_attribute_value_child(container) else False
            if (stated is False or stated == OPEN_CONTEXT) and not json_equal(stated, wanted):
                context["additionalProperties"] = wanted
                changes.append({"path": f"{path}/properties/@context/additionalProperties",
                                "replaced": stated, "wrote": wanted})
        for name, child, multiple in container_children(container):
            if is_element(child):
                settle(child, f"{path}/properties/{rest.json_pointer_component(name)}{'/items' if multiple else ''}")

    settle(result, "")
    return result, changes


def only_settled_context_openness(before: Any, after: Any) -> Optional[str]:
    """The invariant: the result is exactly each container's @context openness settled by its children."""
    expected, _changes = settle_context_openness(before)
    for path, was, now in differences(before, after):
        if not path.endswith("/properties/@context/additionalProperties") \
                or not (was is False or json_equal(was, OPEN_CONTEXT)) \
                or not (now is False or json_equal(now, OPEN_CONTEXT)):
            return path or "/"
    for path, _was, _now in differences(expected, after):
        return path or "/"
    return None


USER_KEYS = ("pav:createdBy", "oslc:modifiedBy")


def restate_user_iris_in_current_form(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write every legacy creator and modifier IRI in a document in the current user-IRI form.

    The document's own ``pav:createdBy`` and ``oslc:modifiedBy`` are reached, and so are those of every
    element and field a template or element embeds. Each becomes the ``https://metadatacenter.org/users/``
    IRI of the same user. A verbatim write copies only the document's own modifier into the graph,
    and the repair tool holds any write that would change what the graph records, so a graph still
    holding the legacy form is written only with ``--replace-graph-provenance``.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [walk(item, f"{path}/{index}") for index, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        result = {}
        for key, value in node.items():
            here = f"{path}/{rest.json_pointer_component(key)}"
            current = current_form_of(value) if key in USER_KEYS else None
            if current is not None:
                result[key] = current
                changes.append({"path": here, "replaced": value, "wrote": current})
            else:
                result[key] = walk(value, here)
        return result

    return walk(copy.deepcopy(artifact), ""), changes


def only_restated_user_iris(before: Any, after: Any) -> Optional[str]:
    """The invariant: every change is a creator or modifier IRI written in its current form."""
    for path, was, now in differences(before, after):
        key = path.rsplit("/", 1)[-1]
        if key not in USER_KEYS or now is None or now != current_form_of(was):
            return path or "/"
    return None


def declaration_for_value(template: Any, pointer: str) -> tuple[Optional[dict], str]:
    """The declaration governing an instance value, and the pointer to the value itself.

    A change inside a value is reported at the key that moved — ``/age/@value`` or
    ``/Species/rdfs:label`` rather than the field itself — and a repeating field puts an index
    between the value and its name, so both are stepped over to reach the declaration that governs
    what sits there.

    The longest route that resolves is the one taken, rather than a fixed list of keys to strip. A
    container may declare a child named for a model keyword, and assuming such a segment is always
    part of a value would read that child as something else.
    """
    parts = [s for s in pointer.split("/") if s]
    while True:
        value_pointer = "/" + "/".join(parts) if parts else ""
        found = declaration_at(template, value_pointer)
        if found is not None or not parts:
            return found, value_pointer
        parts.pop()


def child_declaration_at(template: Any, pointer: str) -> tuple[Optional[dict], bool]:
    """The declaration a pointer's last segment names, and whether it is declared as repeating."""
    head, _sep, tail = pointer.rpartition("/")
    name = tail.replace("~1", "/").replace("~0", "~")
    parent = declaration_at(template, head) if head else template
    if not isinstance(parent, dict):
        return None, False
    for child_name, child, multiple in container_children(parent):
        if child_name == name:
            return child, multiple
    return None, False


def wrap_instance_occurrence(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Put a lone occurrence in the list its template declares.

    A child the template declares as repeating takes a JSON array whether it holds one occurrence or
    several, and an instance written while the field held a single value carries the occurrence bare.
    The content is not in question: the same occurrence, in the list the declaration calls for.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, container: Any, path: str) -> Any:
        if not isinstance(node, dict):
            return node
        result = copy.deepcopy(node)
        for name, child, multiple in container_children(container):
            if name not in result:
                continue
            here = f"{path}/{rest.json_pointer_component(name)}"
            value = result[name]
            if multiple and not isinstance(value, list):
                result[name] = value = [value]
                changes.append({"path": here, "replaced": "one value", "wrote": "a list of one"})
            if not is_element(child):
                continue
            if isinstance(value, list):
                result[name] = [walk(item, child, f"{here}/{index}")
                                for index, item in enumerate(value)]
            elif isinstance(value, dict):
                result[name] = walk(value, child, here)
        return result

    return walk(instance, template, ""), changes


def only_wrapped_occurrences(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change is one occurrence becoming a list holding exactly it."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if was is ABSENT or now is ABSENT:
            return path or "/"
        if not isinstance(now, list) or len(now) != 1 or now[0] != was:
            return path or "/"
        if type(now[0]) is not type(was):
            return path or "/"
        _declaration, multiple = child_declaration_at(template, path)
        if not multiple:
            return path or "/"
    return None


def unwrap_instance_occurrence(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Take a lone occurrence out of a list its template does not declare as one.

    A child the template declares as holding one value takes the occurrence itself, and a list of
    one says exactly what the bare occurrence says. A longer list does not: which of several
    survives is a decision, so a list holding more than one is left as it stands rather than being
    cut down. An empty list is the model's form for absence under a repeating declaration, and
    becomes this field's own form for absence.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, container: Any, path: str) -> Any:
        if not isinstance(node, dict):
            return node
        result = copy.deepcopy(node)
        for name, child, multiple in container_children(container):
            if name not in result:
                continue
            here = f"{path}/{rest.json_pointer_component(name)}"
            value = result[name]
            if not multiple and isinstance(value, list) and len(value) <= 1:
                settled = value[0] if value else empty_instance_value(child, False)
                result[name] = value = settled
                changes.append({"path": here, "replaced": f"a list of {len(value) if isinstance(value, list) else 1}",
                                "wrote": "one value"})
            if not is_element(child):
                continue
            if isinstance(value, list):
                result[name] = [walk(item, child, f"{here}/{index}")
                                for index, item in enumerate(value)]
            elif isinstance(value, dict):
                result[name] = walk(value, child, here)
        return result

    return walk(instance, template, ""), changes


def only_unwrapped_occurrences(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change is a list of nought or one becoming what it held."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if was is ABSENT or now is ABSENT or not isinstance(was, list) or len(was) > 1:
            return path or "/"
        declaration, multiple = child_declaration_at(template, path)
        if declaration is None or multiple:
            return path or "/"
        expected = was[0] if was else empty_instance_value(declaration, False)
        if now != expected or type(now) is not type(expected):
            return path or "/"
    return None


def holds_a_literal(definition: Any) -> bool:
    """Whether the field's rendered schema gives its instance value a ``@value``."""
    properties = definition.get("properties") if isinstance(definition, dict) else None
    return isinstance(properties, dict) and "@value" in properties


def settle_instance_empty_shape(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write an absent value in the form its own field takes.

    The model has two forms for absence and they are not interchangeable: ``{"@value": null}`` where
    the field holds a literal, ``{}`` where it holds an IRI, since ``@id: null`` is not legal
    JSON-LD. A field that changed from one kind to the other, or an instance built by something that
    knew only one form, carries the wrong one, and the rendered schema admits only its own — so the
    instance fails on a value that says nothing either way.

    Three shapes are settled and no others: an empty object where the field holds a literal, a null
    literal where it holds an IRI, and a null ``@id``. Each says the field is empty and each is
    replaced by the other way of saying exactly that, so nothing can be lost. A value carrying
    anything at all is left as it stands, including where its shape disagrees with the declaration:
    moving content between the two forms is a different repair and a larger claim.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict):
            return value
        if holds_a_literal(definition):
            if value != {}:
                return value
            settled: dict[str, Any] = {"@value": None}
            if demands_value_type(definition):
                datatype = declared_value_type(definition)
                if datatype is not None:
                    settled["@type"] = datatype
        else:
            if value not in ({"@value": None}, {"@id": None}):
                return value
            settled = {}
        changes.append({"path": path, "replaced": json.dumps(value, sort_keys=True),
                        "wrote": json.dumps(settled, sort_keys=True)})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_settled_empty_shapes(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change replaces one stated absence with the form its field takes."""
    if not isinstance(template, dict):
        return "/"
    settled: set[str] = set()
    for path, _was, _now in differences(before, after):
        definition, here = declaration_for_value(template, path)
        if here in settled:
            continue
        if definition is None or is_element(definition):
            return path or "/"
        old_value, new_value = value_at(before, here), value_at(after, here)
        if holds_a_literal(definition):
            wanted: Any = {"@value": None}
            if demands_value_type(definition) and declared_value_type(definition) is not None:
                wanted["@type"] = declared_value_type(definition)
            if old_value != {} or new_value != wanted:
                return path or "/"
        else:
            if old_value not in ({"@value": None}, {"@id": None}) or new_value != {}:
                return path or "/"
        settled.add(here)
    return None


def value_at(document: Any, pointer: str) -> Any:
    """What a document holds at a pointer, or ``None`` where the path does not reach."""
    current = document
    for segment in [s for s in pointer.split("/") if s]:
        name = segment.replace("~1", "/").replace("~0", "~")
        if isinstance(current, list):
            if not name.isdigit() or int(name) >= len(current):
                return None
            current = current[int(name)]
        elif isinstance(current, dict):
            if name not in current:
                return None
            current = current[name]
        else:
            return None
    return current


def pinned_context_value(entry: Any) -> Any:
    """The single value a ``@context`` schema entry allows, where it allows exactly one.

    A term is pinned in one of two shapes. A prefix or a property IRI is a string with a
    one-value ``enum``. A JSON-LD term definition is a small object — ``{"@type": "xsd:string"}``
    for a literal, ``{"@type": "@id"}`` for a reference — whose own properties are each pinned the
    same way. Anything else leaves the instance a choice, and a choice is not the template's to make
    on its behalf.
    """
    if not isinstance(entry, dict):
        return ABSENT
    values = entry.get("enum")
    if isinstance(values, list) and len(values) == 1 and isinstance(values[0], str):
        return values[0]
    if entry.get("type") != "object":
        return ABSENT
    mapped = entry.get("properties")
    if not isinstance(mapped, dict) or not mapped:
        return ABSENT
    built = {}
    for name, inner in mapped.items():
        value = pinned_context_value(inner)
        if value is ABSENT:
            return ABSENT
        built[name] = value
    return built


def required_context_entries(container: Any) -> dict[str, Any]:
    """Each ``@context`` entry a container requires and pins to a single value.

    An instance's ``@context`` carries the prefix declarations the model uses and the JSON-LD term
    definitions for its own provenance, as well as a property IRI per declared field. The template
    states all of them: what it requires, and what each may be. Where it admits exactly one value,
    the entry is the template's to supply rather than the instance's.
    """
    properties = container.get("properties") if isinstance(container, dict) else None
    context = properties.get("@context") if isinstance(properties, dict) else None
    if not isinstance(context, dict):
        return {}
    required = context.get("required")
    mapped = context.get("properties")
    if not isinstance(required, list) or not isinstance(mapped, dict):
        return {}
    wanted = {}
    for name in required:
        value = pinned_context_value(mapped.get(name))
        if value is not ABSENT:
            wanted[name] = value
    return wanted


def complete_instance_context(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give an instance the ``@context`` entries its template requires and states.

    A template requires certain terms in an instance's ``@context`` and pins each to a single
    permitted IRI: the prefixes the model itself uses, and a property IRI per declared field. An
    instance written before a term was required simply lacks it, and no amount of content makes up
    for it, because the schema names it as a missing required property.

    Only an entry the template pins to one value is written, and only where the instance has none.
    An entry already there is left alone even where it differs — reconciling that is what
    ``align-instance-context-iris`` is for, and the two are separate so that adding a term never
    quietly rewrites one.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, container: Any, path: str) -> Any:
        if not isinstance(node, dict):
            return node
        result = copy.deepcopy(node)
        context = result.get("@context")
        if isinstance(context, dict):
            for name, wanted in required_context_entries(container).items():
                if name not in context:
                    context[name] = wanted
                    changes.append({"path": f"{path}/@context/{rest.json_pointer_component(name)}",
                                    "replaced": None, "wrote": wanted})
        for name, child, _multiple in container_children(container):
            if not is_element(child) or name not in result:
                continue
            here = f"{path}/{rest.json_pointer_component(name)}"
            value = result[name]
            if isinstance(value, list):
                result[name] = [walk(item, child, f"{here}/{index}")
                                for index, item in enumerate(value)]
            elif isinstance(value, dict):
                result[name] = walk(value, child, here)
        return result

    return walk(instance, template, ""), changes


def only_added_context_entries(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change adds a ``@context`` term the template requires and pins."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        head, _sep, name = path.rpartition("/")
        if was is not ABSENT or not head.endswith("/@context"):
            return path or "/"
        container = declaration_at(template, head[: -len("/@context")]) or template
        wanted = required_context_entries(container)
        term = name.replace("~1", "/").replace("~0", "~")
        if term not in wanted or now != wanted[term]:
            return path or "/"
    return None


def literal_json_types(definition: Any) -> set[str]:
    """The JSON types a field's rendered schema allows its ``@value`` to take."""
    properties = definition.get("properties") if isinstance(definition, dict) else None
    entry = properties.get("@value") if isinstance(properties, dict) else None
    declared = entry.get("type") if isinstance(entry, dict) else None
    if isinstance(declared, str):
        return {declared}
    if isinstance(declared, list):
        return {t for t in declared if isinstance(t, str)}
    return set()


def restated_literal(value: Any, allowed: set[str]) -> Any:
    """The same literal written as the schema's own JSON type, or ``ABSENT`` where it cannot be.

    A number and the digits that spell it are the same literal, and CEDAR's rendered schema pins
    which of the two an instance carries. The restatement has to survive a round trip: a string
    becomes a number only where writing that number back gives the string it came from, so nothing
    is rounded, re-based or silently normalised on the way.
    """
    if isinstance(value, bool) or value is None:
        return ABSENT
    if isinstance(value, str) and "string" not in allowed and {"number", "integer"} & allowed:
        text = value.strip()
        if text != value:
            return ABSENT
        try:
            number: Any = int(text)
        except ValueError:
            try:
                number = float(text)
            except ValueError:
                return ABSENT
        if "integer" in allowed and "number" not in allowed and not isinstance(number, int):
            return ABSENT
        return number if str(number) == text else ABSENT
    if isinstance(value, (int, float)) and "string" in allowed \
            and not {"number", "integer"} & allowed:
        return str(value)
    return ABSENT


def restate_instance_literal(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a literal as the JSON type its field's schema states.

    CEDAR renders a numeric field's ``@value`` as a JSON number in some templates and as the string
    that spells it in others, following what the field declares, and an instance written against one
    rendering does not validate against the other. The content is the same literal either way; only
    its JSON type differs.

    The restatement must survive a round trip, so ``"826"`` becomes ``826`` and ``826`` becomes
    ``"826"``, while ``"LSJDK=1213"``, ``"007"`` and ``"1e3"`` are left exactly as they are. A value
    that cannot be restated without changing what it says is not this repair's to change.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or "@value" not in value:
            return value
        allowed = literal_json_types(definition)
        if not allowed:
            return value
        restated = restated_literal(value["@value"], allowed)
        if restated is ABSENT:
            return value
        settled = dict(value)
        settled["@value"] = restated
        changes.append({"path": f"{path}/@value", "replaced": value["@value"], "wrote": restated})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_restated_literals(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change restates one literal as its schema's type, saying the same thing."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if not path.endswith("/@value") or was is ABSENT or now is ABSENT:
            return path or "/"
        definition, _where = declaration_for_value(template, path)
        if definition is None:
            return path or "/"
        if restated_literal(was, literal_json_types(definition)) != now:
            return path or "/"
        # The two must spell each other: a restatement that does not round-trip is a different value.
        if str(was).strip() != str(now).strip():
            return path or "/"
    return None


def instance_static_names(container: Any) -> set[str]:
    """The children a container declares that render nothing and hold nothing."""
    return {name for name, child, _multiple in container_children(container)
            if isinstance(child, dict) and child.get(AT_TYPE) == STATIC_AT_TYPE}


def drop_static_field_from_instance(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove a static field an instance was given.

    A static field is a heading, a break or a block of rich text: it renders in the form and holds
    nothing, so it is not a property of an instance and CEDAR's editor writes none. Where an
    instance carries one it was copied from the template that made it, and the rendered schema
    demands of it a ``_content`` the instance has no business holding, so it cannot validate.

    The key goes whether or not it holds anything. A static field has no instance representation at
    all, so text found under one is not a value in a field — it is content with nowhere in the model
    to live, and no edit to the instance can give it one. Where such content is discarded the change
    record states it, and the stored body is kept, so the loss is visible and reversible rather than
    silent.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def walk(node: Any, container: Any, path: str) -> Any:
        if not isinstance(node, dict):
            return node
        result = copy.deepcopy(node)
        for name in instance_static_names(container):
            if name not in result:
                continue
            here = f"{path}/{rest.json_pointer_component(name)}"
            discarded = (json.dumps(result[name], sort_keys=True)[:200]
                         if carries_a_value(result[name]) else None)
            changes.append({"path": here, "replaced": name, "wrote": None,
                            **({"discarded": discarded} if discarded else {})})
            del result[name]
            context = result.get("@context")
            if isinstance(context, dict) and name in context:
                del context[name]
        for name, child, _multiple in container_children(container):
            if not is_element(child) or name not in result:
                continue
            here = f"{path}/{rest.json_pointer_component(name)}"
            value = result[name]
            if isinstance(value, list):
                result[name] = [walk(item, child, f"{here}/{index}")
                                for index, item in enumerate(value)]
            elif isinstance(value, dict):
                result[name] = walk(value, child, here)
        return result

    return walk(instance, template, ""), changes


def only_dropped_static_fields(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every change removes an empty key the template declares as a static field."""
    if not isinstance(template, dict):
        return "/"
    for path, was, now in differences(before, after):
        if now is not ABSENT or was is ABSENT:
            return path or "/"
        head, _sep, tail = path.rpartition("/")
        name = tail.replace("~1", "/").replace("~0", "~")
        if head.endswith("/@context"):
            # The term maps the name to its property IRI; it goes with the key, not with content.
            container = declaration_at(template, head[: -len("/@context")]) or template
        else:
            container = declaration_at(template, head) if head else template
        if not isinstance(container, dict) or name not in instance_static_names(container):
            return path or "/"
    return None


def settle_instance_iri_value(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Take an ``@value`` out of a field whose schema admits only an IRI.

    A controlled-term field holds ``@id`` and a label, and its rendered schema names no ``@value`` at
    all, so an instance carrying one does not validate however ordinary the content looks. Three
    shapes say nothing the field cannot say properly: a ``@value`` holding nothing, one holding an
    absolute IRI where the value states no ``@id``, and one repeating the ``@id`` already there.

    Only those are settled. A ``@value`` holding a term's label — ``"Tatum, J. L."`` — is left
    exactly as it stands: the label alone does not determine the IRI, resolving it means asking the
    terminology the field is constrained to, and inventing one would say the instance points at a
    term nobody chose.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or holds_a_literal(definition) or "@value" not in value:
            return value
        held = value.get("@value")
        settled = {key: inner for key, inner in value.items() if key != "@value"}
        if held in (None, ""):
            wrote = "the empty form the field takes"
        elif isinstance(held, str) and rest.is_absolute_iri(held.strip()) and not value.get("@id"):
            settled["@id"] = held.strip()
            wrote = "the same IRI, stated as @id"
        elif isinstance(held, str) and value.get("@id") == held.strip():
            wrote = "nothing; the IRI was already stated"
        else:
            return value          # a label, or free text: where it belongs is not settled here
        changes.append({"path": f"{path}/@value", "replaced": held, "wrote": wrote})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_settled_iri_values(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: an ``@value`` only ever goes, and only where the IRI it held is kept."""
    if not isinstance(template, dict):
        return "/"
    seen: set[str] = set()
    for path, _was, _now in differences(before, after):
        definition, here = declaration_for_value(template, path)
        if here in seen:
            continue
        if definition is None or is_element(definition) or holds_a_literal(definition):
            return path or "/"
        old, new = value_at(before, here), value_at(after, here)
        if not isinstance(old, dict) or not isinstance(new, dict) or "@value" in new:
            return path or "/"
        expected = {key: inner for key, inner in old.items() if key != "@value"}
        held = old.get("@value")
        if isinstance(held, str) and held.strip() and rest.is_absolute_iri(held.strip()) \
                and not old.get("@id"):
            expected["@id"] = held.strip()
        elif held not in (None, "") and not (isinstance(held, str)
                                             and old.get("@id") == held.strip()):
            return path or "/"    # content went that this repair does not speak for
        if new != expected:
            return path or "/"
        seen.add(here)
    return None


# The term each label in a controlled field resolves to, keyed by template IRI, then by the route to
# the field, then by the label an instance carries. Supplied through --terms, never inferred: a label
# does not determine an IRI, and the answer comes from asking the terminology the field is
# constrained to. A mapping to ``null`` says the label states no value, which is what "NA" means.
TERMS: dict[str, dict[str, dict[str, Any]]] = {}


def term_label_held(value: Any) -> Optional[str]:
    """The label a controlled field's value names a term by, where it does not point at the term.

    The label sits either under ``@value``, where the schema admits none, or under ``rdfs:label``
    with no ``@id`` beside it, which is a label in the right place with the term it labels missing.
    """
    if not isinstance(value, dict) or value.get("@id"):
        return None
    held = value.get("@value") if "@value" in value else value.get("rdfs:label")
    return held if isinstance(held, str) else None


def settled_term_value(value: dict, term: Optional[dict]) -> dict:
    """A controlled field's value once its label is put behind ``term``, or emptied where it is None."""
    from_label = "@value" not in value
    settled = {key: inner for key, inner in value.items() if key != "@value"}
    if term is not None:
        settled["@id"] = term["@id"]
        settled["rdfs:label"] = term["rdfs:label"]
    elif from_label:
        settled.pop("rdfs:label", None)
        if not settled.get("@id"):
            settled.pop("@id", None)
    return settled


def settle_instance_term_label(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Put a controlled field's value behind the term its label names.

    A controlled-term field holds ``@id`` and a label, and an instance that carries the label alone —
    under ``@value``, where the schema admits none, or under ``rdfs:label`` with no ``@id`` — names a
    term without pointing at it. The term is
    supplied rather than inferred: which IRI a label names is a fact about the ontology the field is
    constrained to, and the table is built by asking it.

    A label the table maps to nothing is emptied instead. That is what a field holding ``"NA"`` says:
    not a term, but that there is none, and the model already has a form for saying so.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    based_on = instance.get("schema:isBasedOn")
    fields = TERMS.get(based_on) if isinstance(based_on, str) else None
    if not fields:
        return copy.deepcopy(instance), []
    changes: list[dict[str, Any]] = []

    def visit(value: Any, definition: Any, path: str) -> Any:
        if not isinstance(value, dict) or holds_a_literal(definition):
            return value
        label = term_label_held(value)
        if label is None:
            return value
        # The walk numbers a repeating field's occurrences; the table speaks about the field.
        route = re.sub(r"/\d+(?=/|$)", "", path)
        known = fields.get(route)
        if not known or label.strip() not in known:
            return value
        term = known[label.strip()]
        settled = settled_term_value(value, term)
        wrote = "nothing; the label stated no value" if term is None else term["@id"]
        changes.append({"path": path, "replaced": label, "wrote": wrote})
        return settled

    return walk_instance(instance, template, "", visit), changes


def only_settled_term_labels(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: a label only ever becomes the term the table names for it, or absence."""
    if not isinstance(template, dict) or not isinstance(before, dict):
        return "/"
    based_on = before.get("schema:isBasedOn")
    fields = TERMS.get(based_on) if isinstance(based_on, str) else {}
    seen: set[str] = set()
    for path, _was, _now in differences(before, after):
        definition, here = declaration_for_value(template, path)
        if here in seen:
            continue
        if definition is None or is_element(definition) or holds_a_literal(definition):
            return path or "/"
        old, new = value_at(before, here), value_at(after, here)
        if not isinstance(old, dict) or not isinstance(new, dict):
            return path or "/"
        label = term_label_held(old)
        route = re.sub(r"/\d+(?=/|$)", "", here)
        known = (fields or {}).get(route) or {}
        if label is None or label.strip() not in known:
            return path or "/"
        if new != settled_term_value(old, known[label.strip()]):
            return path or "/"
        seen.add(here)
    return None


# Fields an operator has decided should hold free text rather than a term, keyed by template IRI.
# Supplied through --free-fields, never inferred: whether a field was meant to be controlled is a
# decision about what the template means, and only its owner can take it.
FREE_FIELDS: dict[str, list[str]] = {}

# What a controlled-term field's instance value may carry, and what a free-text one may.
CONTROLLED_VALUE_PROPERTIES = ("@id",)
TERM_CONSTRAINT_KEYS = ("ontologies", "branches", "classes", "valueSets")


def free_controlled_field(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Let a named field hold free text instead of a term.

    A controlled-term field renders with ``@id`` among the properties its instance value may carry
    and no ``@value`` at all, so an instance holding a label rather than a term cannot validate. Where
    the terminology has no term for what people are actually writing, the field was never really
    controlled, and the template is what needs changing.

    Two things move together, because either alone leaves the field incoherent: the value's shape
    loses ``@id`` and gains ``@value``, and the constraint loses the ontologies, branches, classes
    and value sets it named. Everything else the field declares is untouched, including its
    identifier, its label and whether it is required.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    wanted = FREE_FIELDS.get(artifact.get(AT_ID) or "") or []
    if not wanted:
        return copy.deepcopy(artifact), []
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    declarations = result.get("properties")
    if not isinstance(declarations, dict):
        raise TransformRefused("the artifact declares no properties")
    for name in wanted:
        entry = declarations.get(name)
        holder = entry.get("items") if isinstance(entry, dict) and "items" in entry else entry
        if not isinstance(holder, dict):
            continue
        properties = holder.get("properties")
        if not isinstance(properties, dict) or "@value" in properties:
            continue          # already free text; saying so twice is not a change
        properties.pop("@id", None)
        properties["@value"] = {"type": ["string", "null"]}
        required = holder.get("required")
        if isinstance(required, list):
            holder["required"] = [r for r in required if r != "@id"]
        constraints = holder.get("_valueConstraints")
        if isinstance(constraints, dict):
            for key in TERM_CONSTRAINT_KEYS:
                if constraints.get(key):
                    constraints[key] = []
        changes.append({"path": f"/properties/{rest.json_pointer_component(name)}",
                        "replaced": "a controlled term", "wrote": "free text"})
    return result, changes


def only_freed_controlled_fields(before: Any, after: Any) -> Optional[str]:
    """The invariant: only the named fields changed, and only from a term to free text."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "/"
    wanted = set(FREE_FIELDS.get(before.get(AT_ID) or "") or [])
    for path, was, now in differences(before, after):
        parts = [p.replace("~1", "/").replace("~0", "~") for p in path.split("/") if p]
        if len(parts) < 2 or parts[0] != "properties" or parts[1] not in wanted:
            return path or "/"
        inside = parts[2:]
        # Only three places may move, and each only in the one direction the repair states.
        if inside[:1] == ["items"]:
            inside = inside[1:]
        if inside[:1] == ["properties"] and inside[1:] == ["@id"]:
            if now is not ABSENT:
                return path
        elif inside[:1] == ["properties"] and inside[1:] == ["@value"]:
            if was is not ABSENT or now != {"type": ["string", "null"]}:
                return path
        elif inside[:1] == ["required"]:
            if not isinstance(now, list) or "@id" in now or was is ABSENT:
                return path
        elif inside[:1] == ["_valueConstraints"] and inside[1:2] and inside[1] in TERM_CONSTRAINT_KEYS:
            if now != []:
                return path
        else:
            return path
    return None


LIST_VALUE_SLOT = {"type": ["string", "null"]}


def iri_slotted_text_list(definition: Any) -> bool:
    """Whether a list field offering text options declares an IRI value slot instead of ``@value``.

    A list whose options are literals holds one of those labels, which is a literal value. Declaring
    ``@id`` rather than ``@value`` makes every choice an author can make invalid, and neither library
    has an IRI-valued list to read the field as. Only a field with literal options and no vocabulary
    constraint qualifies, and only while its ``required`` demands nothing but ``@id`` and
    ``rdfs:label``, so no demand of its own is replaced by one it did not make.
    """
    if not isinstance(definition, dict) or definition.get(AT_TYPE) != FIELD_AT_TYPE:
        return False
    ui = definition.get("_ui")
    properties = definition.get("properties")
    constraints = definition.get("_valueConstraints")
    required = definition.get(REQUIRED_KEY, [])
    return (isinstance(ui, dict) and ui.get("inputType") == "list" and isinstance(properties, dict)
            and AT_ID in properties and AT_VALUE not in properties and isinstance(constraints, dict)
            and bool(constraints.get("literals")) and not term_constrained(definition)
            and isinstance(required, list) and set(required) <= SETTLEABLE_LITERAL_DEMANDS)


def settle_list_value_slot(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Give a text-option list the ``@value`` slot in place of ``@id``, and the ``required`` it calls for.

    The slot takes the place ``@id`` held among the declared properties, and the list is the one both
    libraries write for a literal field.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    for path, node in schema_context_nodes(result):
        if not iri_slotted_text_list(node):
            continue
        properties = node["properties"]
        removed = properties[AT_ID]
        node["properties"] = {(AT_VALUE if key == AT_ID else key): (dict(LIST_VALUE_SLOT) if key == AT_ID else value)
                              for key, value in properties.items()}
        changes.append({"path": path + "/properties/" + AT_ID, "replaced": removed, "wrote": None})
        changes.append({"path": path + "/properties/" + AT_VALUE, "replaced": None, "wrote": dict(LIST_VALUE_SLOT)})
        wanted = [AT_VALUE]
        stored = node.get(REQUIRED_KEY)
        changes.append({"path": path + "/" + REQUIRED_KEY, "replaced": stored, "wrote": wanted})
        keys = list(node)
        node[REQUIRED_KEY] = wanted
        if REQUIRED_KEY not in keys and "description" in keys:
            for key in keys[keys.index("description") + 1:]:
                node[key] = node.pop(key)
    return result, changes


def only_settled_list_value_slots(before: Any, after: Any) -> Optional[str]:
    """Every difference must be such a list trading ``@id`` for ``@value`` and stating ``["@value"]``."""
    allowed: dict[str, Any] = {}
    for path, node in schema_context_nodes(before):
        if iri_slotted_text_list(node):
            allowed[path + "/properties/" + AT_ID] = ABSENT
            allowed[path + "/properties/" + AT_VALUE] = LIST_VALUE_SLOT
            allowed[path + "/" + REQUIRED_KEY] = [AT_VALUE]
    for path, old, new in differences(before, after):
        if path in allowed and (new is ABSENT if allowed[path] is ABSENT else new == allowed[path]):
            continue
        # A same-length list that changed is reported entry by entry, under the list's own path.
        parent = path.rsplit("/", 1)[0]
        if parent in allowed and value_at(after, parent) == allowed[parent]:
            continue
        return path or "/"
    return None


# Fields an operator has decided are term fields despite a numeric or temporal input type, keyed by
# artifact IRI: a child name, or "" for a standalone field itself. Supplied through
# --term-input-fields, never inferred, since which half of such a field is wrong is a decision.
TERM_INPUT_FIELDS: dict[str, list[str]] = {}
# What only a numeric or a temporal field carries, which a term field has no use for.
NUMERIC_TEMPORAL_UI_KEYS = ("temporalGranularity", "timezoneEnabled", "inputTimeFormat")
NUMERIC_TEMPORAL_CONSTRAINT_KEYS = ("temporalType", "numberType", "minValue", "maxValue", "decimalPlace",
                                    "unitOfMeasure")


def term_input_field_nodes(artifact: Any) -> list[tuple[str, dict]]:
    """The named fields of an artifact that qualify, with their pointers."""
    found = []
    for name in TERM_INPUT_FIELDS.get(artifact.get(AT_ID) or "", []) if isinstance(artifact, dict) else []:
        if name == "":
            node, base = artifact, ""
        else:
            node = term_field_holder(artifact.get("properties"), name)
            entry = (artifact.get("properties") or {}).get(name)
            base = "/properties/" + rest.json_pointer_component(name) + ("/items" if node is not entry else "")
        if not isinstance(node, dict) or node.get(AT_TYPE) != FIELD_AT_TYPE:
            continue
        ui = node.get("_ui")
        properties = node.get("properties")
        if (isinstance(ui, dict) and ui.get("inputType") in ("numeric", "temporal") and term_constrained(node)
                and isinstance(properties, dict) and AT_ID in properties and AT_VALUE not in properties):
            found.append((base, node))
    return found


def retype_as_term_field(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Make a named numeric or temporal field that holds terms the controlled-term field it already is.

    A field that draws on a vocabulary and declares only an ``@id`` slot holds terms, whatever its
    input type says, while both libraries read a ``numeric`` or ``temporal`` input type as a literal
    and render the field as one. Only the named fields change, and only in three ways: the input type
    becomes ``textfield``, which is how a controlled-term field is written, and the interface settings
    and constraints that only a numeric or temporal field carries are removed. The vocabulary, the
    value slot and everything else the field declares stay as they are.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    for base, node in term_input_field_nodes(result):
        ui, constraints = node["_ui"], node.get("_valueConstraints") or {}
        changes.append({"path": base + "/_ui/inputType", "replaced": ui["inputType"], "wrote": "textfield"})
        ui["inputType"] = "textfield"
        for key in NUMERIC_TEMPORAL_UI_KEYS:
            if key in ui:
                changes.append({"path": base + "/_ui/" + key, "replaced": ui.pop(key), "wrote": None})
        for key in NUMERIC_TEMPORAL_CONSTRAINT_KEYS:
            if key in constraints:
                changes.append({"path": base + "/_valueConstraints/" + key, "replaced": constraints.pop(key),
                                "wrote": None})
    return result, changes


def only_retyped_term_fields(before: Any, after: Any) -> Optional[str]:
    """Every difference must be a named field's input type becoming textfield, or a removed setting."""
    allowed: dict[str, Any] = {}
    for base, _node in term_input_field_nodes(before):
        allowed[base + "/_ui/inputType"] = "textfield"
        for key in NUMERIC_TEMPORAL_UI_KEYS:
            allowed[base + "/_ui/" + key] = ABSENT
        for key in NUMERIC_TEMPORAL_CONSTRAINT_KEYS:
            allowed[base + "/_valueConstraints/" + key] = ABSENT
    for path, old, new in differences(before, after):
        if path in allowed and (new is ABSENT if allowed[path] is ABSENT else new == allowed[path]):
            continue
        return path or "/"
    return None


# Controlled-term fields to write in the form cedar-artifact-library renders them, keyed by artifact
# IRI: the artifact's fingerprint when the plan was made, and for each field's pointer the value slot,
# constraints and `required` the library rendered for it. Supplied through --canonical-term-fields and
# made by rendering the stored artifact with the library, never written by hand.
CANONICAL_TERM_FIELDS: dict[str, Any] = {}
# The keys of a field the plan sets, and the ones it removes where the library renders none.
CANONICAL_TERM_SET_KEYS = ("properties", "_valueConstraints")
CANONICAL_TERM_DROP_KEYS = (REQUIRED_KEY, "skos:altLabel")


def canonical_term_targets(artifact: Any) -> list[tuple[str, dict, dict]]:
    """The planned fields of an artifact, with the stored node and the canonical form planned for it."""
    plan = CANONICAL_TERM_FIELDS.get(artifact.get(AT_ID)) if isinstance(artifact, dict) else None
    if not isinstance(plan, dict):
        return []
    found = []
    for pointer, canonical in (plan.get("fields") or {}).items():
        node = artifact if pointer == "" else value_at(artifact, pointer)
        if isinstance(node, dict) and node.get(AT_TYPE) == FIELD_AT_TYPE and term_constrained(node):
            found.append((pointer, node, canonical))
    return found


def apply_canonical_term_fields(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write planned controlled-term fields as the library renders them.

    A text field that carries a vocabulary constraint is a controlled-term field to both libraries,
    whatever its stored value slot says, and they render it with the ``@id`` slot, no ``required``
    and the constraint block of a term field. The plan holds that rendering for each field, made from
    the stored artifact, and is refused if the artifact has changed since. Only the value slot, the
    constraints and ``required`` are touched, with an empty ``skos:altLabel``, which the library does
    not render. Everything else the field and the artifact declare is kept as stored.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    plan = CANONICAL_TERM_FIELDS.get(artifact.get(AT_ID))
    if not isinstance(plan, dict):
        return copy.deepcopy(artifact), []
    digest = artifact_fingerprint(artifact)
    if digest == plan.get("afterSha256"):
        return copy.deepcopy(artifact), []
    if digest != plan.get("beforeSha256"):
        raise TransformRefused("the artifact changed since its canonical rendering; regenerate the plan")
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    for pointer, node, canonical in canonical_term_targets(result):
        for key in CANONICAL_TERM_SET_KEYS:
            if node.get(key) != canonical[key]:
                changes.append({"path": pointer + "/" + key, "replaced": node.get(key), "wrote": canonical[key]})
                node[key] = copy.deepcopy(canonical[key])
        for key in CANONICAL_TERM_DROP_KEYS:
            if key in node and key not in canonical:
                if key == "skos:altLabel" and node[key] != []:
                    raise TransformRefused(f"{pointer}: skos:altLabel holds labels the plan would drop")
                changes.append({"path": pointer + "/" + key, "replaced": node.pop(key), "wrote": None})
    if artifact_fingerprint(result) != plan.get("afterSha256"):
        raise TransformRefused("the candidate does not match the planned canonical rendering")
    return result, changes


def only_canonical_term_fields(before: Any, after: Any) -> Optional[str]:
    """Every difference must be inside a planned field's value slot or constraints, or a planned removal."""
    targets = {pointer: canonical for pointer, _node, canonical in canonical_term_targets(before)}
    for path, old, new in differences(before, after):
        pointer = next((p for p in targets if path.startswith(p + "/")), None)
        if pointer is None:
            return path or "/"
        key = path[len(pointer) + 1:].split("/", 1)[0].replace("~1", "/").replace("~0", "~")
        node = after if pointer == "" else value_at(after, pointer)
        if key in CANONICAL_TERM_SET_KEYS:
            if node.get(key) != targets[pointer][key]:
                return path
        elif key in CANONICAL_TERM_DROP_KEYS and path == pointer + "/" + key:
            if new is not ABSENT or key in targets[pointer]:
                return path
        else:
            return path
    return None


# Fields an operator has decided are the numeric or temporal literals their input type says, although
# they declare an IRI value slot and a vocabulary, keyed by artifact IRI: a child name, or "" for a
# standalone field. Supplied through --literal-input-fields, never inferred: which half of such a field
# is wrong is a decision, the mirror of the one --term-input-fields records.
LITERAL_INPUT_FIELDS: dict[str, list[str]] = {}
# The datatype each library assumes when a numeric or temporal field names none.
DEFAULT_LITERAL_DATATYPES = {"numeric": ("numberType", "xsd:decimal"), "temporal": ("temporalType", "xsd:dateTime")}


def literal_input_field_nodes(artifact: Any) -> list[tuple[str, dict]]:
    """The named numeric or temporal fields of an artifact that declare an IRI slot and a vocabulary."""
    found = []
    for name in LITERAL_INPUT_FIELDS.get(artifact.get(AT_ID) or "", []) if isinstance(artifact, dict) else []:
        if name == "":
            node, base = artifact, ""
        else:
            node = term_field_holder(artifact.get("properties"), name)
            entry = (artifact.get("properties") or {}).get(name)
            base = "/properties/" + rest.json_pointer_component(name) + ("/items" if node is not entry else "")
        if not isinstance(node, dict) or node.get(AT_TYPE) != FIELD_AT_TYPE:
            continue
        ui = node.get("_ui")
        properties = node.get("properties")
        if (isinstance(ui, dict) and ui.get("inputType") in DEFAULT_LITERAL_DATATYPES
                and isinstance(node.get("_valueConstraints"), dict) and isinstance(properties, dict)
                and AT_ID in properties and AT_VALUE not in properties):
            found.append((base, node))
    return found


def retype_as_literal_field(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Make a named numeric or temporal field that declares an IRI slot the literal its input type says.

    The field gives up the vocabulary it names and its ``@id`` slot, and takes the ``@value`` slot,
    the ``required`` list and the datatype both libraries write for a numeric or temporal field. A
    datatype it already states is kept; where it states none, the one the libraries assume is
    written out. Its instances hold whatever the IRI slot allowed, so each one needs
    settle-stray-iri-literal, and the two run together.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    for base, node in literal_input_field_nodes(result):
        constraints = node["_valueConstraints"]
        for group in TERM_CONSTRAINT_GROUPS:
            if constraints.get(group):
                changes.append({"path": base + "/_valueConstraints/" + group, "replaced": constraints[group], "wrote": []})
                constraints[group] = []
        key, datatype = DEFAULT_LITERAL_DATATYPES[node["_ui"]["inputType"]]
        if key not in constraints:
            changes.append({"path": base + "/_valueConstraints/" + key, "replaced": None, "wrote": datatype})
            constraints[key] = datatype
        removed = node["properties"][AT_ID]
        node["properties"] = {(AT_VALUE if name == AT_ID else name): (dict(LIST_VALUE_SLOT) if name == AT_ID else value)
                              for name, value in node["properties"].items()}
        changes.append({"path": base + "/properties/" + AT_ID, "replaced": removed, "wrote": None})
        changes.append({"path": base + "/properties/" + AT_VALUE, "replaced": None, "wrote": dict(LIST_VALUE_SLOT)})
        wanted = [AT_VALUE, AT_TYPE]
        if node.get(REQUIRED_KEY) != wanted:
            changes.append({"path": base + "/" + REQUIRED_KEY, "replaced": node.get(REQUIRED_KEY), "wrote": wanted})
            node[REQUIRED_KEY] = wanted
    return result, changes


def only_retyped_literal_fields(before: Any, after: Any) -> Optional[str]:
    """Every difference must be one a named field makes in becoming its numeric or temporal literal."""
    allowed: dict[str, Any] = {}
    for base, node in literal_input_field_nodes(before):
        for group in TERM_CONSTRAINT_GROUPS:
            allowed[base + "/_valueConstraints/" + group] = []
        key, datatype = DEFAULT_LITERAL_DATATYPES[node["_ui"]["inputType"]]
        allowed[base + "/_valueConstraints/" + key] = datatype
        allowed[base + "/properties/" + AT_ID] = ABSENT
        allowed[base + "/properties/" + AT_VALUE] = LIST_VALUE_SLOT
        allowed[base + "/" + REQUIRED_KEY] = [AT_VALUE, AT_TYPE]
    for path, old, new in differences(before, after):
        if path in allowed and (new is ABSENT if allowed[path] is ABSENT else new == allowed[path]):
            continue
        # A same-length list that changed is reported entry by entry, under the list's own path.
        parent = path.rsplit("/", 1)[0]
        if parent in allowed and value_at(after, parent) == allowed[parent]:
            continue
        return path or "/"
    return None


def stray_iri_literal_names(instance: Any, template: Any) -> list[tuple[str, dict]]:
    """The named fields whose instance value is a bare IRI, with the empty literal each should hold."""
    if not isinstance(instance, dict) or not isinstance(template, dict):
        return []
    found = []
    for name in LITERAL_INPUT_FIELDS.get(instance.get("schema:isBasedOn") or "", []):
        holder = term_field_holder(template.get("properties"), name)
        if holder is None or holder is not template["properties"].get(name):
            continue
        ui = holder.get("_ui") if isinstance(holder.get("_ui"), dict) else {}
        properties = holder.get("properties") if isinstance(holder.get("properties"), dict) else {}
        if ui.get("inputType") not in DEFAULT_LITERAL_DATATYPES or AT_VALUE not in properties or AT_ID in properties:
            continue
        value = instance.get(name)
        if isinstance(value, dict) and isinstance(value.get(AT_ID), str) and set(value) <= {AT_ID, "rdfs:label"}:
            key, default = DEFAULT_LITERAL_DATATYPES[ui["inputType"]]
            datatype = (holder.get("_valueConstraints") or {}).get(key) or default
            found.append((name, {AT_VALUE: None, AT_TYPE: datatype}))
    return found


def settle_stray_iri_literal(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write a named literal field that holds a bare IRI as the empty literal it should hold.

    The IRI is what an editor wrote while the field wrongly declared an IRI slot, not a value anyone
    entered, and it cannot be read as a number or a date. Only the fields retype-as-literal-field has
    made literal, as its plan names them, are touched, and only where the value is an ``@id`` alone or
    with its label. The pre-image keeps the IRI.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    result = copy.deepcopy(instance)
    changes: list[dict[str, Any]] = []
    for name, empty in stray_iri_literal_names(instance, template):
        changes.append({"path": "/" + rest.json_pointer_component(name), "replaced": result[name], "wrote": empty})
        result[name] = empty
    return result, changes


def only_settled_stray_iri_literals(before: Any, after: Any, template: Any) -> Optional[str]:
    """Every difference must be a named field's bare IRI becoming its empty literal."""
    wanted = dict(stray_iri_literal_names(before, template))
    for path, old, new in differences(before, after):
        parts = [p.replace("~1", "/").replace("~0", "~") for p in path.split("/") if p]
        if not parts or parts[0] not in wanted or after.get(parts[0]) != wanted[parts[0]]:
            return path or "/"
    return None


# Fields an operator has decided hold terms, keyed by template IRI. Supplied through --term-fields,
# never inferred: a field declaring both value slots says nothing about which it is for, and what its
# instances hold is evidence an operator weighs rather than a rule a repair can apply.
TERM_FIELDS: dict[str, list[str]] = {}


def term_field_holder(declarations: Any, name: str) -> Optional[dict]:
    """The named child's field definition, unwrapped from a multiple child's array."""
    entry = declarations.get(name) if isinstance(declarations, dict) else None
    holder = entry.get("items") if isinstance(entry, dict) and entry.get("type") == "array" else entry
    return holder if isinstance(holder, dict) and holder.get(AT_TYPE) == FIELD_AT_TYPE else None


def declares_unused_value_slot(holder: dict) -> bool:
    """Whether a vocabulary-constrained field also declares a ``@value`` slot."""
    properties = holder.get("properties")
    return (isinstance(properties, dict) and AT_VALUE in properties and AT_ID in properties
            and term_constrained(holder))


def settle_term_value_slot(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Drop the unused ``@value`` slot from a named field that holds terms.

    A field that carries a vocabulary constraint and declares both ``@value`` and ``@id`` lets an
    instance hold free text where the constraint calls for a term. Where every instance holds a term,
    the ``@value`` slot is a leftover of whatever generated the field, and the field is the
    controlled-term one both libraries write: ``@id``, ``@type`` and ``rdfs:label``, and no
    ``required``. A ``required`` naming ``@value`` loses that entry, since the slot it names goes.
    Only the named fields change, and a template takes the repair only when every dependent instance
    still validates.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    wanted = TERM_FIELDS.get(artifact.get(AT_ID) or "") or []
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    for name in wanted:
        holder = term_field_holder(result.get("properties"), name)
        if holder is None or not declares_unused_value_slot(holder):
            continue
        base = "/properties/" + rest.json_pointer_component(name) \
            + ("/items" if holder is not result["properties"][name] else "")
        removed = holder["properties"].pop(AT_VALUE)
        changes.append({"path": base + "/properties/" + AT_VALUE, "replaced": removed, "wrote": None})
        required = holder.get(REQUIRED_KEY)
        if isinstance(required, list) and AT_VALUE in required:
            holder[REQUIRED_KEY] = [key for key in required if key != AT_VALUE]
            changes.append({"path": base + "/" + REQUIRED_KEY, "replaced": required, "wrote": holder[REQUIRED_KEY]})
    return result, changes


def only_settled_term_value_slot(before: Any, after: Any) -> Optional[str]:
    """Every difference must be a named term field losing its ``@value`` slot, or that slot's demand."""
    if not isinstance(before, dict):
        return "/"
    allowed: dict[str, Any] = {}
    for name in TERM_FIELDS.get(before.get(AT_ID) or "") or []:
        holder = term_field_holder(before.get("properties"), name)
        if holder is None or not declares_unused_value_slot(holder):
            continue
        base = "/properties/" + rest.json_pointer_component(name) \
            + ("/items" if holder is not before["properties"][name] else "")
        allowed[base + "/properties/" + AT_VALUE] = ABSENT
        required = holder.get(REQUIRED_KEY)
        if isinstance(required, list) and AT_VALUE in required:
            allowed[base + "/" + REQUIRED_KEY] = [key for key in required if key != AT_VALUE]
    # Removing an entry shortens the list, which `differences` reports at the list's own path.
    for path, old, new in differences(before, after):
        if path not in allowed:
            return path or "/"
        if allowed[path] is ABSENT:
            if new is not ABSENT:
                return path
        elif new != allowed[path]:
            return path
    return None


# How a generator wrote "nothing selected" into a field that holds terms: an empty literal.
EMPTY_TERM_LITERALS = ({"@value": ""}, {"@value": "", "@type": "xsd:string"})


def empty_term_literal_names(instance: Any, template: Any) -> list[str]:
    """The named term fields whose value in this instance is an empty literal."""
    names = TERM_FIELDS.get(instance.get("schema:isBasedOn") or "") or []
    declarations = template.get("properties") if isinstance(template, dict) else None
    found = []
    for name in names:
        holder = term_field_holder(declarations, name)
        if holder is None or holder is not declarations.get(name) or not term_constrained(holder):
            continue
        value = instance.get(name)
        if isinstance(value, dict) and value in EMPTY_TERM_LITERALS:
            found.append(name)
    return found


def settle_empty_term_literal(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Write an empty named term field as ``{}``, the form absence takes in a field holding terms.

    A value of ``{"@value": ""}`` says nothing was chosen, in the form a literal field uses. The
    field holds terms, so once its template declares only ``@id`` the literal form is refused
    although it carries nothing. ``{}`` says the same thing in the field's own form, and is also
    valid while the template still declares both slots, so the instance validates before and after
    the template changes. Only a value that is exactly an empty literal is touched: one carrying a
    term, or any text at all, is left as it stands.
    """
    if not isinstance(template, dict):
        raise TransformRefused("the template this instance names could not be read")
    if not isinstance(instance, dict):
        raise TransformRefused("artifact is not a JSON object")
    result = copy.deepcopy(instance)
    changes: list[dict[str, Any]] = []
    for name in empty_term_literal_names(instance, template):
        changes.append({"path": "/" + rest.json_pointer_component(name), "replaced": result[name], "wrote": {}})
        result[name] = {}
    return result, changes


def only_settled_empty_term_literals(before: Any, after: Any, template: Any) -> Optional[str]:
    """Every difference must be a named term field's empty literal becoming ``{}``."""
    allowed = set(empty_term_literal_names(before, template)) if isinstance(before, dict) else set()
    for path, old, new in differences(before, after):
        parts = [p.replace("~1", "/").replace("~0", "~") for p in path.split("/") if p]
        if not parts or parts[0] not in allowed or after.get(parts[0]) != {}:
            return path or "/"
    return None


# Fields an operator has decided a template should declare, keyed by template IRI. Supplied through
# --declare-fields, never inferred: instances carry keys a template does not declare for two quite
# different reasons, and only its owner knows which applies. Where the key is a field that was
# renamed, the answer is a rename; where the field was added to the instances and never to the
# template, the answer is to declare it, and that is what this carries out.
#
# Each declaration names the field, what it holds, whether it may repeat, and the two identifiers it
# will be written under. The identifiers are stated rather than minted so that the file says exactly
# what will be written and a second run changes nothing.
DECLARED_FIELDS: dict[str, list[dict[str, Any]]] = {}

DECLARATION_KEYS = {"name", "description", "kind", "multiple", "classes", "propertyIri", "fieldId"}
LITERAL_VALUE_PROPERTIES = {"@value", "@type", "rdfs:label"}


def field_model(declarations: dict, kind: str) -> Optional[dict]:
    """A field this template already declares of the kind wanted, to take the boilerplate from.

    A field declaration carries more than the decision behind it: a ``@context`` block, a schema
    version, provenance, the shape its value may take. Copying a sibling keeps the new field
    consistent with the template it joins rather than with whatever the tool was written against.
    The choice is by name so that it does not depend on key order.
    """
    for name in sorted(k for k in declarations if isinstance(declarations.get(k), dict)):
        entry = declarations[name]
        holder = entry.get("items") if "items" in entry else entry
        if not isinstance(holder, dict) or holder.get(AT_TYPE) != FIELD_AT_TYPE:
            continue
        properties = holder.get("properties")
        if not isinstance(properties, dict):
            continue
        controlled = "@id" in properties and "@value" not in properties
        if (kind == "iri") == controlled:
            return holder
    return None


def declared_field(model: dict, declaration: dict) -> dict:
    """One field declaration, built from a sibling's boilerplate and this declaration's decision."""
    field = copy.deepcopy(model)
    field[AT_ID] = declaration["fieldId"]
    field["schema:name"] = declaration["name"]
    field["schema:description"] = declaration.get("description") or ""
    field["title"] = f"{declaration['name']} field schema"
    field["description"] = f"{declaration['name']} field schema"
    field.pop("skos:prefLabel", None)
    field.pop("skos:altLabel", None)
    if declaration["kind"] == "iri":
        field["_valueConstraints"] = {"requiredValue": False, "ontologies": [], "valueSets": [],
                                      "classes": copy.deepcopy(declaration.get("classes") or []),
                                      "branches": [], "multipleChoice": False}
    else:
        field["_valueConstraints"] = {"requiredValue": False}
    return field


def declare_instance_field(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Declare a field the template's instances already carry.

    An instance may hold a key its template never declared, and the template's own
    ``additionalProperties`` decides what happens next: it admits a plain literal and nothing else,
    so a key holding a term, or a list, cannot validate however the instance is written. Where the
    field is real and only the template is behind, declaring it is the repair.

    A declared field is required to be present, so every instance of the template gains the key,
    including the ones that validate today. Those hold it empty, which ``complete-instance`` writes,
    and they must be repaired in the same campaign or the template change leaves them invalid.
    """
    if not isinstance(artifact, dict):
        raise TransformRefused("artifact is not a JSON object")
    wanted = DECLARED_FIELDS.get(artifact.get(AT_ID) or "") or []
    if not wanted:
        return copy.deepcopy(artifact), []
    result = copy.deepcopy(artifact)
    declarations = result.get("properties")
    if not isinstance(declarations, dict):
        raise TransformRefused("the artifact declares no properties")
    context = declarations.get("@context")
    if not isinstance(context, dict) or not isinstance(context.get("properties"), dict):
        raise TransformRefused("the artifact declares no @context properties")
    required = result.get("required")
    if not isinstance(required, list):
        raise TransformRefused("the artifact states no required properties")
    interface = result.get("_ui")
    if not isinstance(interface, dict) or not isinstance(interface.get("order"), list):
        raise TransformRefused("the artifact states no field order")
    changes: list[dict[str, Any]] = []
    for declaration in wanted:
        if not isinstance(declaration, dict) or not DECLARATION_KEYS.issuperset(declaration):
            raise TransformRefused("a declaration names something this repair does not write")
        for key in ("name", "kind", "propertyIri", "fieldId"):
            if not declaration.get(key):
                raise TransformRefused(f"a declaration states no {key}")
        if declaration["kind"] not in ("iri", "literal"):
            raise TransformRefused("a declaration states a kind that is neither iri nor literal")
        name = declaration["name"]
        if name in declarations:
            continue          # already declared; saying so twice is not a change
        model = field_model(declarations, declaration["kind"])
        if model is None:
            raise TransformRefused(f"the template declares no {declaration['kind']} field to follow")
        field = declared_field(model, declaration)
        declarations[name] = ({"type": "array", "minItems": 1, "items": field}
                              if declaration.get("multiple") else field)
        context["properties"][name] = {"enum": [declaration["propertyIri"]]}
        required.append(name)
        interface["order"].append(name)
        for place, value in (("propertyLabels", name),
                             ("propertyDescriptions", declaration.get("description") or "")):
            if isinstance(interface.get(place), dict):
                interface[place][name] = value
        wrote = "a controlled field" if declaration["kind"] == "iri" else "a free-text field"
        changes.append({"path": f"/properties/{rest.json_pointer_component(name)}",
                        "replaced": None, "wrote": wrote})
    return result, changes


def only_declared_fields(before: Any, after: Any) -> Optional[str]:
    """The invariant: the named fields were declared, and nothing the template already said moved."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "/"
    wanted = [d for d in (DECLARED_FIELDS.get(before.get(AT_ID) or "") or [])
              if isinstance(d, dict) and d.get("name")
              and d["name"] not in (before.get("properties") or {})]
    names = [d["name"] for d in wanted]
    by_name = {d["name"]: d for d in wanted}
    if len(set(names)) != len(names):
        return "/properties"
    for path, was, now in differences(before, after):
        parts = [p.replace("~1", "/").replace("~0", "~") for p in path.split("/") if p]
        if parts[:1] == ["properties"] and parts[1:2] and parts[1] in by_name and len(parts) == 2:
            if was is not ABSENT or not isinstance(now, dict):
                return path
        elif parts[:3] == ["properties", "@context", "properties"] and len(parts) == 4:
            declaration = by_name.get(parts[3])
            if declaration is None or was is not ABSENT \
                    or now != {"enum": [declaration["propertyIri"]]}:
                return path
        elif parts == ["required"]:
            if not isinstance(was, list) or now != was + names:
                return path
        elif parts == ["_ui", "order"]:
            if not isinstance(was, list) or now != was + names:
                return path
        elif parts[:2] in (["_ui", "propertyLabels"], ["_ui", "propertyDescriptions"]) \
                and len(parts) == 3 and parts[2] in by_name:
            if was is not ABSENT:
                return path
        else:
            return path or "/"
    return None


SCHEMA_CONTEXT_TYPES = frozenset(
    "https://schema.metadatacenter.org/core/" + name
    for name in ("Template", "TemplateElement", "TemplateField", "StaticTemplateField")
)
BIBO_NAMESPACE = "http://purl.org/ontology/bibo/"


def schema_context_nodes(node: Any, path: str = "") -> Iterator[tuple[str, dict]]:
    """Visit only schema declarations, never instance-context property schemas or annotations."""
    if not isinstance(node, dict):
        return
    if node.get("type") == "array":
        yield from schema_context_nodes(node.get("items"), path + "/items")
        return
    types = node.get("@type")
    types = types if isinstance(types, list) else [types]
    if not any(isinstance(t, str) and t in SCHEMA_CONTEXT_TYPES for t in types):
        return
    yield path, node
    properties = node.get("properties")
    if isinstance(properties, dict):
        for name, value in properties.items():
            yield from schema_context_nodes(value, path + "/properties/" + rest.json_pointer_component(name))


def complete_schema_bibo_context(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Supply Java's canonical prefix only where an existing schema context omits it."""
    result = copy.deepcopy(artifact)
    changes = []
    for path, node in schema_context_nodes(result):
        context = node.get("@context")
        if isinstance(context, dict) and "bibo" not in context:
            context["bibo"] = BIBO_NAMESPACE
            changes.append({"path": path + "/@context/bibo", "wrote": BIBO_NAMESPACE})
    return result, changes


def only_added_schema_bibo_context(before: Any, after: Any) -> Optional[str]:
    allowed = {
        path + "/@context/bibo"
        for path, node in schema_context_nodes(before)
        if isinstance(node.get("@context"), dict) and "bibo" not in node["@context"]
    }
    for path, was, now in differences(before, after):
        if path not in allowed or was is not ABSENT or now != BIBO_NAMESPACE:
            return path or "/"
    return None


# --------------------------------------------------------------------------------------------------
# Annotations nested into their node
#
# Every node that carries a non-empty ``_annotations`` object must map ``_annotations`` to ``@nest`` in
# its own ``@context``; without it JSON-LD reads the annotations as an undefined term rather than as
# statements about the node, and the validator refuses the artifact. The rule and its scope mirror
# CedarValidator.collectAnnotationErrors: a ``properties`` object is a set of JSON Schema declarations,
# so the ``_annotations`` it declares is a schema rather than annotations, and an annotation's own value
# is never searched for further annotations.
# --------------------------------------------------------------------------------------------------

ANNOTATIONS = "_annotations"
ANNOTATIONS_NEST = "@nest"
NEST_ANNOTATIONS_ERROR = r".*@context must map _annotations to @nest.*"
# The last of the standard terms a template instance's @context carries, after which the writers put
# the nesting term and before which no child property mapping stands.
INSTANCE_CONTEXT_LAST_STANDARD_TERM = "skos:notation"


def _nests_annotations(context: Any) -> bool:
    return isinstance(context, dict) and context.get(ANNOTATIONS) == ANNOTATIONS_NEST \
        and type(context.get(ANNOTATIONS)) is str


def unnested_annotation_nodes(artifact: Any, refuse: bool = True) -> Iterator[tuple[str, dict]]:
    """Every node whose non-empty ``_annotations`` its own ``@context`` does not nest, with its pointer.

    A node whose ``@context`` is missing, is not an object, or maps ``_annotations`` to anything but
    ``@nest`` is not one this repair can speak for: adding a context, or overwriting a mapping someone
    wrote, would change what the artifact says. Under ``refuse`` it raises TransformRefused; otherwise
    it is passed over, which is how the invariant enumerates the places a transform may have written.
    """
    schema = not _is_template_instance(artifact)

    def walk(node: Any, path: str, declarations: bool = False) -> Iterator[tuple[str, dict]]:
        if isinstance(node, list):
            for index, value in enumerate(node):
                yield from walk(value, f"{path}/{index}")
            return
        if not isinstance(node, dict):
            return
        annotations = node.get(ANNOTATIONS)
        if not declarations and isinstance(annotations, dict) and annotations:
            context = node.get("@context")
            if not _nests_annotations(context):
                where = f"{path}/@context"
                if not isinstance(context, dict):
                    if refuse:
                        raise TransformRefused(f"{where or '/'}: a node with annotations has no @context object "
                                               "to nest them in")
                elif ANNOTATIONS in context:
                    if refuse:
                        raise TransformRefused(f"{where}/{ANNOTATIONS}: maps _annotations to "
                                               f"{json.dumps(context[ANNOTATIONS])}, not @nest")
                else:
                    yield path, node
        for name, value in node.items():
            if name == ANNOTATIONS:
                continue
            # A child itself can be called "properties", including in an instance.
            yield from walk(value, f"{path}/{rest.json_pointer_component(name)}",
                            schema and not declarations and name == "properties")

    yield from walk(artifact, "")


def _is_template_instance(artifact: Any) -> bool:
    return isinstance(artifact, dict) and "schema:isBasedOn" in artifact


def _nested_context(context: dict, instance: bool) -> dict:
    """The context with the nesting term where the JSON writers put it, every other entry in its place.

    A template instance's writers put it right after the last standard term, ``skos:notation``, so it
    precedes the child property mappings; with no ``skos:notation`` it goes last. A schema artifact's
    and a value constraint's go last.
    """
    result: dict = {}
    placed = False
    for name, value in context.items():
        result[name] = value
        if instance and not placed and name == INSTANCE_CONTEXT_LAST_STANDARD_TERM:
            result[ANNOTATIONS] = ANNOTATIONS_NEST
            placed = True
    if not placed:
        result[ANNOTATIONS] = ANNOTATIONS_NEST
    return result


def nest_annotations_context(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Map ``_annotations`` to ``@nest`` in the ``@context`` of every node whose annotations it does not nest.

    Each such ``@context`` gains one entry, placed where the JSON writers place it, and nothing else
    changes. A second run over a repaired artifact finds nothing.
    """
    result = copy.deepcopy(artifact)
    instance = _is_template_instance(result)
    changes: list[dict[str, Any]] = []
    for path, node in list(unnested_annotation_nodes(result)):
        node["@context"] = _nested_context(node["@context"], instance)
        changes.append({"path": f"{path}/@context/{ANNOTATIONS}", "replaced": None, "wrote": ANNOTATIONS_NEST})
    return result, changes


def _pointer_target(document: Any, pointer: str) -> Any:
    node = document
    for part in pointer.split("/")[1:]:
        part = part.replace("~1", "/").replace("~0", "~")
        node = node[int(part)] if isinstance(node, list) else node[part]
    return node


def only_nested_annotations_context(before: Any, after: Any) -> Optional[str]:
    """The invariant: each change is a ``"_annotations": "@nest"`` added where the transform may add one.

    Removing those entries again must give back the stored artifact exactly, key order included, and
    each added entry must stand where the writers put it. Returns the first offending pointer.
    """
    allowed = {f"{path}/@context/{ANNOTATIONS}" for path, _node in unnested_annotation_nodes(before, refuse=False)}
    added: list[str] = []
    for path, was, now in differences(before, after):
        if path not in allowed or was is not ABSENT or type(now) is not str or now != ANNOTATIONS_NEST:
            return path or "/"
        added.append(path)
    missing = allowed.difference(added)
    if missing:
        return min(missing)
    instance = _is_template_instance(before)
    restored = copy.deepcopy(after)
    for path in added:
        context_path = path[: -len(f"/{ANNOTATIONS}")]
        context = _pointer_target(restored, context_path)
        if list(_nested_context({k: v for k, v in context.items() if k != ANNOTATIONS}, instance)) != list(context):
            return path
        del context[ANNOTATIONS]
    if json.dumps(restored, ensure_ascii=False) != json.dumps(before, ensure_ascii=False):
        return "/"
    return None


REQUIRED_REMOVALS: dict[str, Any] = {}
# ModelNodeNames.TEMPLATE_SCHEMA_ARTIFACT_JSON_SCHEMA_REQUIRED / ELEMENT_... in Java.
PARENT_REQUIRED_BASE = {
    "https://schema.metadatacenter.org/core/Template": frozenset({
        "@context", "@id", "schema:isBasedOn", "schema:name", "schema:description",
        "pav:createdOn", "pav:createdBy", "pav:lastUpdatedOn", "oslc:modifiedBy",
    }),
    ELEMENT_AT_TYPE: frozenset({"@context", "@id"}),
}


def artifact_fingerprint(artifact: Any) -> str:
    return hashlib.sha256(json.dumps(artifact, sort_keys=True, ensure_ascii=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def drop_reviewed_required_entries(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Apply an exact, Java-compared plan; refuse any source drift since the comparison."""
    plan = REQUIRED_REMOVALS.get(artifact.get("@id")) if isinstance(artifact, dict) else None
    if not isinstance(plan, dict):
        raise TransformRefused("no Java-reviewed required-removals plan for this artifact")
    digest = artifact_fingerprint(artifact)
    if digest == plan.get("afterSha256"):
        return copy.deepcopy(artifact), []
    if digest != plan.get("beforeSha256"):
        raise TransformRefused("source changed since Java required-list comparison; regenerate the plan")
    result = copy.deepcopy(artifact)
    changes = []
    for change in plan.get("changes", []):
        path = change["path"]
        if not path.endswith("/required"):
            raise TransformRefused("required-removals plan contains a non-required path")
        parent_path = path[:-len("/required")]
        parent = value_at(result, parent_path) if parent_path else result
        if not isinstance(parent, dict) or not json_equal(parent.get("required"), change["before"]):
            raise TransformRefused("required-removals plan does not match " + path)
        parent["required"] = copy.deepcopy(change["after"])
        changes.append({"path": path, "replaced": change["before"], "wrote": change["after"]})
    if artifact_fingerprint(result) != plan.get("afterSha256"):
        raise TransformRefused("required-removals candidate does not match the reviewed digest")
    return result, changes


def only_dropped_reviewed_required_entries(before: Any, after: Any) -> Optional[str]:
    """Permit only removal of noncanonical, non-child parent demands; preserve list order."""
    nodes = dict(schema_context_nodes(before))
    for path, old, new in differences(before, after):
        if not path.endswith("/required"):
            return path or "/"
        parent = nodes.get(path[:-len("/required")])
        kind = parent.get("@type") if parent else None
        if not isinstance(kind, str) or kind not in PARENT_REQUIRED_BASE:
            return path
        if not isinstance(old, list) or not isinstance(new, list) \
                or not all(isinstance(v, str) for v in old + new):
            return path
        preserved = PARENT_REQUIRED_BASE[kind] | {name for name, _, _ in container_children(parent)}
        removed = set(old) - set(new)
        if not removed or removed & preserved or new != [v for v in old if v not in removed]:
            return path
    return None


SCHEMA_SHAPE_PLANS: dict[str, Any] = {}


def apply_reviewed_schema_shapes(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Apply Java-reviewed nullable identifiers and stale UI-order removals to a pinned source."""
    plan = SCHEMA_SHAPE_PLANS.get(artifact.get("@id")) if isinstance(artifact, dict) else None
    if not isinstance(plan, dict):
        raise TransformRefused("no Java-reviewed schema-shape plan for this artifact")
    digest = artifact_fingerprint(artifact)
    if digest == plan.get("afterSha256"):
        return copy.deepcopy(artifact), []
    if digest != plan.get("beforeSha256"):
        raise TransformRefused("source changed since Java schema-shape comparison; regenerate the plan")
    result = copy.deepcopy(artifact)
    changes = []
    for change in plan.get("changes", []):
        path = change["path"]
        if not path.endswith(("/properties/@id/type", "/_ui/order")):
            raise TransformRefused("schema-shape plan contains an unsupported path")
        parent_path, key = path.rsplit("/", 1)
        parent = value_at(result, parent_path)
        if not isinstance(parent, dict) or not json_equal(parent.get(key), change["before"]):
            raise TransformRefused("schema-shape plan does not match " + path)
        parent[key] = copy.deepcopy(change["after"])
        changes.append({"path": path, "replaced": change["before"], "wrote": change["after"]})
    if artifact_fingerprint(result) != plan.get("afterSha256"):
        raise TransformRefused("schema-shape candidate does not match the reviewed digest")
    return result, changes


def only_reviewed_schema_shapes(before: Any, after: Any) -> Optional[str]:
    nodes = dict(schema_context_nodes(before))
    for path, old, new in differences(before, after):
        if path.endswith("/properties/@id/type"):
            if path[:-len("/properties/@id/type")] not in nodes \
                    or old != "string" or new != ["string", "null"]:
                return path
        elif path.endswith("/_ui/order"):
            node = nodes.get(path[:-len("/_ui/order")])
            if not node or not isinstance(node.get("@type"), str) \
                    or node["@type"] not in PARENT_REQUIRED_BASE \
                    or not isinstance(node.get("properties"), dict) \
                    or not isinstance(old, list) or not isinstance(new, list) \
                    or not all(isinstance(v, str) for v in old + new):
                return path
            removed = set(old) - set(new)
            if not removed or removed & set(node["properties"]) \
                    or new != [v for v in old if v not in removed]:
                return path
        else:
            return path or "/"
    return None


CONTEXT_OBJECT_PLANS: dict[str, Any] = {}
CONTEXT_OBJECT_DATATYPES = {
    "rdfs:label": "xsd:string", "schema:name": "xsd:string",
    "schema:description": "xsd:string", "skos:notation": "xsd:string",
    "pav:createdOn": "xsd:dateTime", "pav:lastUpdatedOn": "xsd:dateTime",
    "schema:isBasedOn": "@id", "pav:derivedFrom": "@id",
    "pav:createdBy": "@id", "oslc:modifiedBy": "@id",
}


def complete_reviewed_context_object_types(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Add object typing only after Java comparison and a complete dependent-instance check."""
    plan = CONTEXT_OBJECT_PLANS.get(artifact.get("@id")) if isinstance(artifact, dict) else None
    if not isinstance(plan, dict):
        raise TransformRefused("no instance-checked context-object plan for this template")
    check = plan.get("instanceCheck", {})
    if check.get("conflicts") != [] or check.get("indexed") != check.get("fetched") \
            or not isinstance(check.get("indexed"), int) or check["indexed"] < 0:
        raise TransformRefused("dependent-instance check is incomplete or reports conflicts")
    digest = artifact_fingerprint(artifact)
    if digest == plan.get("afterSha256"):
        return copy.deepcopy(artifact), []
    if digest != plan.get("beforeSha256"):
        raise TransformRefused("template changed since the instance check; regenerate the plan")
    result = copy.deepcopy(artifact)
    changes = []
    allowed = {"/properties/@context/properties/" + name + "/type" for name in CONTEXT_OBJECT_DATATYPES}
    for change in plan.get("changes", []):
        path = change["path"]
        if path not in allowed or change.get("wrote") != "object":
            raise TransformRefused("unsupported context-object addition")
        parent = value_at(result, path[:-len("/type")])
        if not isinstance(parent, dict) or "type" in parent:
            raise TransformRefused("context-object addition is not absent at " + path)
        parent["type"] = "object"
        changes.append({"path": path, "wrote": "object"})
    if artifact_fingerprint(result) != plan.get("afterSha256"):
        raise TransformRefused("context-object candidate differs from the instance-checked plan")
    return result, changes


def only_completed_context_object_types(before: Any, after: Any) -> Optional[str]:
    if not isinstance(before, dict) or before.get("@type") != "https://schema.metadatacenter.org/core/Template":
        return "/"
    allowed = {"/properties/@context/properties/" + name + "/type": datatype
               for name, datatype in CONTEXT_OBJECT_DATATYPES.items()}
    for path, old, new in differences(before, after):
        if path not in allowed or old is not ABSENT or new != "object":
            return path or "/"
        parent = value_at(before, path[:-len("/type")])
        expected = {"properties": {"@type": {"type": "string", "enum": [allowed[path]]}}}
        if not json_equal(parent, expected):
            return path
    return None


def restore_null_standard_context(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Restore explicitly approved null standard context definitions, using template-pinned datatypes."""
    if not isinstance(instance, dict) or not isinstance(template, dict) \
            or instance.get("schema:isBasedOn") != template.get("@id"):
        raise TransformRefused("instance does not name the supplied template")
    context = instance.get("@context")
    definitions = template.get("properties", {}).get("@context", {}).get("properties", {})
    if not isinstance(context, dict) or not isinstance(definitions, dict):
        raise TransformRefused("instance or template context is not an object")
    if context.get("xsd") != "http://www.w3.org/2001/XMLSchema#":
        raise TransformRefused("instance has a noncanonical xsd prefix")
    result = copy.deepcopy(instance)
    changes = []
    for name, datatype in CONTEXT_OBJECT_DATATYPES.items():
        if name not in context or context[name] is not None:
            continue
        definition = definitions.get(name)
        expected = {"properties": {"@type": {"type": "string", "enum": [datatype]}}}
        if not json_equal(definition, expected) and not json_equal(definition, {**expected, "type": "object"}):
            raise TransformRefused("template does not canonically pin " + name)
        value = {"@type": datatype}
        result["@context"][name] = value
        changes.append({"path": "/@context/" + name, "replaced": None, "wrote": value})
    return result, changes


def only_restored_null_standard_context(before: Any, after: Any, template: Any) -> Optional[str]:
    for path, old, new in differences(before, after):
        parts = path.split("/")
        if len(parts) != 3 or parts[1] != "@context" or parts[2] not in CONTEXT_OBJECT_DATATYPES \
                or old is not None or new != {"@type": CONTEXT_OBJECT_DATATYPES[parts[2]]}:
            return path or "/"
    return None


def has_orphan_literal_actions(node: Any) -> bool:
    if not isinstance(node, dict) or node.get("@type") != FIELD_AT_TYPE \
            or node.get("_ui", {}).get("inputType") != "textfield":
        return False
    properties = node.get("properties")
    constraints = node.get("_valueConstraints")
    return (isinstance(properties, dict) and "@value" in properties and "@id" not in properties
            and isinstance(constraints, dict) and isinstance(constraints.get("actions"), list)
            and bool(constraints["actions"])
            and all(group not in constraints or constraints[group] == [] for group in TERM_CONSTRAINT_GROUPS))


def drop_orphan_literal_actions(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove approved orphan vocabulary actions only from unambiguous literal text fields."""
    result = copy.deepcopy(artifact)
    changes = []
    for path, node in schema_context_nodes(result):
        if has_orphan_literal_actions(node):
            removed = node["_valueConstraints"].pop("actions")
            changes.append({"path": path + "/_valueConstraints/actions", "replaced": removed, "wrote": None})
    return result, changes


def only_dropped_orphan_literal_actions(before: Any, after: Any) -> Optional[str]:
    allowed = {path + "/_valueConstraints/actions" for path, node in schema_context_nodes(before)
               if has_orphan_literal_actions(node)}
    for path, old, new in differences(before, after):
        if path not in allowed or new is not ABSENT:
            return path or "/"
    return None


# The approved renames of field children stored under a key the artifact library reserves, by stored
# key. The library refuses every child name that begins with "@", so no editor can open an artifact
# holding one. Each renamed child keeps its property IRI.
RESERVED_CHILD_RENAMES = {"@value": "value", "@Type": "Type", "@xml:lang": "xml:lang"}


def reserved_child_edits(artifact: Any) -> dict[str, tuple[Any, Any]]:
    """The exact edits for the approved reserved child renames, including references."""
    edits = {}
    for path, node in schema_context_nodes(artifact):
        if node.get("@type") not in ("https://schema.metadatacenter.org/core/Template", ELEMENT_AT_TYPE):
            continue
        properties = node.get("properties", {})
        for name, rename in RESERVED_CHILD_RENAMES.items():
            child = properties.get(name)
            if not isinstance(child, dict) or child.get("@type") != FIELD_AT_TYPE:
                continue
            if rename in properties or child.get("schema:name") != name:
                raise TransformRefused("reserved child rename has a conflicting destination or name at " + path)
            old_segment, new_segment = rest.json_pointer_component(name), rest.json_pointer_component(rename)
            renamed = copy.deepcopy(child)
            renamed["schema:name"] = rename
            edits[path + "/properties/" + old_segment] = (child, ABSENT)
            edits[path + "/properties/" + new_segment] = (ABSENT, renamed)
            for suffix in ("/properties/@context/properties", "/_ui/propertyLabels", "/_ui/propertyDescriptions"):
                mapping = value_at(artifact, path + suffix)
                if not isinstance(mapping, dict) or name not in mapping or rename in mapping:
                    raise TransformRefused("missing or conflicting child reference at " + path + suffix)
                old = mapping[name]
                new = rename if suffix == "/_ui/propertyLabels" and old == name else old
                edits[path + suffix + "/" + old_segment] = (old, ABSENT)
                edits[path + suffix + "/" + new_segment] = (ABSENT, new)
            for suffix in ("/required", "/properties/@context/required", "/_ui/order"):
                old = edits[path + suffix][1] if path + suffix in edits else value_at(artifact, path + suffix)
                if not isinstance(old, list) or rename in old:
                    raise TransformRefused("missing or conflicting child list at " + path + suffix)
                new = [rename if v == name else v for v in old]
                if suffix == "/_ui/order" and name not in old:
                    new.append(rename)
                edits[path + suffix] = (value_at(artifact, path + suffix), new)
    return edits


def rename_reserved_child(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    result = copy.deepcopy(artifact)
    changes = []
    for path, (old, new) in reserved_child_edits(artifact).items():
        parent_path, segment = path.rsplit("/", 1)
        parent = value_at(result, parent_path)
        key = segment.replace("~1", "/").replace("~0", "~")
        if new is ABSENT:
            del parent[key]
        else:
            parent[key] = copy.deepcopy(new)
        changes.append({"path": path, "replaced": None if old is ABSENT else old,
                        "wrote": None if new is ABSENT else new})
    return result, changes


def only_renamed_reserved_child(before: Any, after: Any) -> Optional[str]:
    expected = reserved_child_edits(before)
    actual = {path: (old, new) for path, old, new in differences(before, after)}
    # Array element replacements are reported individually when their lengths are unchanged.
    for path, (old, new) in expected.items():
        if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
            for i, (was, now) in enumerate(zip(old, new)):
                if was != now and actual.pop(path + "/" + str(i), None) != (was, now):
                    return path
        elif old is not ABSENT and new is not ABSENT and json_equal(old, new):
            continue
        else:
            pair = actual.pop(path, None)
            if pair is None or not json_equal(pair[0], old) or not json_equal(pair[1], new):
                return path
    return next(iter(actual), None)


def repair_unambiguous_instance_structure(instance: Any, template: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Resolve dangling blank names, IRI-proven whitespace renames and empty element IDs."""
    if not isinstance(instance, dict) or not isinstance(template, dict):
        raise TransformRefused("instance and template must be objects")
    changes = []

    def walk(node: Any, schema: dict, path: str) -> Any:
        if not isinstance(node, dict):
            return copy.deepcopy(node)
        result = copy.deepcopy(node)
        context = result.get("@context")
        declarations = {name: (child, multiple) for name, child, multiple in container_children(schema)}
        iris = declared_context_iris(schema)
        for old in list(result):
            new = old.strip()
            if old == new or old in declarations or new not in declarations or new in result:
                continue
            if not isinstance(context, dict) or old not in context or new in context \
                    or not isinstance(context[old], str) or iris.get(new) != context[old]:
                continue
            result[new] = result.pop(old)
            context[new] = context.pop(old)
            changes.append({"path": path + "/" + rest.json_pointer_component(old),
                            "replaced": old, "wrote": new, "propertyIri": iris[new]})
        if path and result.get("@id") == "" \
                and "null" in schema.get("properties", {}).get("@id", {}).get("type", []):
            if not isinstance(instance.get("@id"), str) or not rest.is_absolute_iri(instance["@id"]):
                raise TransformRefused("minting an element ID requires an absolute root instance ID")
            result["@id"] = ELEMENT_INSTANCE_BASE + str(uuid.uuid5(uuid.NAMESPACE_URL, instance["@id"] + "#element" + path))
            changes.append({"path": path + "/@id", "replaced": "", "wrote": result["@id"]})
        for name, (child, multiple) in declarations.items():
            if name not in result:
                continue
            here = path + "/" + rest.json_pointer_component(name)
            value = result[name]
            if child.get("_ui", {}).get("inputType") == "attribute-value" and isinstance(value, list):
                blank = [v for v in value if isinstance(v, str) and not v.strip()]
                removable = {v for v in blank if v not in result and
                             (not isinstance(context, dict) or v not in context)}
                if removable:
                    result[name] = [v for v in value if not isinstance(v, str) or v not in removable]
                    changes.append({"path": here, "replaced": value, "wrote": result[name]})
            elif is_element(child):
                if isinstance(value, list):
                    result[name] = [walk(v, child, here + "/" + str(i)) for i, v in enumerate(value)]
                elif isinstance(value, dict):
                    result[name] = walk(value, child, here)
        return result

    return walk(instance, template, ""), changes


def only_unambiguous_instance_structure(before: Any, after: Any, template: Any) -> Optional[str]:
    """The invariant: every difference is one of the three changes the repair names, each proved by the
    stored instance and its template.

    A key may lose the whitespace around it, with its context mapping, where the trimmed name is a
    declared child the node lacks and the template maps it to the same IRI. An element's empty
    ``@id`` may become the identifier minted from the instance's own and the element's path, where
    the template lets it be null. An attribute-value list may lose blank names that nothing else in
    its node uses. Stated from the documents and the template, without the transform: a run applies
    the invariant to the transform's own output, so one that re-ran the transform could never fail.
    """
    if not isinstance(before, dict) or not isinstance(after, dict) or not isinstance(template, dict):
        return "/"
    root_id = before.get("@id")

    def first_difference(was: Any, now: Any, path: str) -> Optional[str]:
        return next((pointer for pointer, _, _ in differences(was, now, path)), None)

    def child_fault(was: Any, now: Any, child: dict, node: dict, context: Any, path: str) -> Optional[str]:
        if child.get("_ui", {}).get("inputType") == "attribute-value" and isinstance(was, list):
            unused = [value for value in was if not (
                isinstance(value, str) and not value.strip() and value not in node
                and (not isinstance(context, dict) or value not in context))]
            return None if json_equal(now, was) or json_equal(now, unused) else path
        if is_element(child):
            if isinstance(was, list):
                if not isinstance(now, list) or len(was) != len(now):
                    return path
                for index, (item, changed) in enumerate(zip(was, now)):
                    fault = node_fault(item, changed, child, f"{path}/{index}")
                    if fault is not None:
                        return fault
                return None
            if isinstance(was, dict):
                return node_fault(was, now, child, path)
        return first_difference(was, now, path)

    def node_fault(node: Any, changed: Any, schema: dict, path: str) -> Optional[str]:
        if not isinstance(node, dict) or not isinstance(changed, dict):
            return first_difference(node, changed, path)
        declarations = {name: (child, multiple) for name, child, multiple in container_children(schema)}
        iris = declared_context_iris(schema)
        context = node.get("@context")
        renamed: dict[str, str] = {}
        for new in changed:
            if new in node:
                continue
            sources = [old for old in node if old not in changed and old.strip() == new]
            if len(sources) != 1:
                return f"{path}/{rest.json_pointer_component(new)}"
            old = sources[0]
            if old in declarations or new not in declarations or not isinstance(context, dict) \
                    or not isinstance(context.get(old), str) or new in context or iris.get(new) != context[old]:
                return f"{path}/{rest.json_pointer_component(new)}"
            renamed[new] = old
        for key in node:
            if key not in changed and key not in renamed.values():
                return f"{path}/{rest.json_pointer_component(key)}"
        for key, now in changed.items():
            here = f"{path}/{rest.json_pointer_component(key)}"
            if key == "@context" and isinstance(context, dict):
                moved = {name: value for name, value in context.items() if name not in renamed.values()}
                moved.update({new: context[old] for new, old in renamed.items()})
                fault = first_difference(moved, now, here)
            elif key == "@id" and path and node.get("@id") == "" \
                    and "null" in schema.get("properties", {}).get("@id", {}).get("type", []) \
                    and isinstance(root_id, str) and rest.is_absolute_iri(root_id):
                minted = ELEMENT_INSTANCE_BASE + str(uuid.uuid5(uuid.NAMESPACE_URL, root_id + "#element" + path))
                fault = None if now in ("", minted) else here
            elif key in declarations:
                fault = child_fault(node[renamed.get(key, key)], now, declarations[key][0], node, context, here)
            else:
                fault = first_difference(node[key], now, here)
            if fault is not None:
                return fault
        return None

    return node_fault(before, after, template, "")


STANDARD_CONTEXT_VALUES = {
    "xsd": "http://www.w3.org/2001/XMLSchema#", "pav": "http://purl.org/pav/",
    "schema": "http://schema.org/", "oslc": "http://open-services.net/ns/core#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#", "skos": "http://www.w3.org/2004/02/skos/core#",
    **{name: {"@type": datatype} for name, datatype in CONTEXT_OBJECT_DATATYPES.items()},
}
STANDARD_CONTEXT_PLANS: dict[str, Any] = {}


def apply_reviewed_standard_context(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Apply a fingerprint-pinned standard context plan after checking every indexed instance."""
    plan = STANDARD_CONTEXT_PLANS.get(artifact.get("@id")) if isinstance(artifact, dict) else None
    if not isinstance(plan, dict):
        raise TransformRefused("no reviewed standard context plan")
    if artifact_fingerprint(artifact) == plan.get("afterSha256"):
        return copy.deepcopy(artifact), []
    if artifact_fingerprint(artifact) != plan.get("beforeSha256"):
        raise TransformRefused("artifact changed since standard context review")
    is_template = artifact.get("@type") == "https://schema.metadatacenter.org/core/Template"
    if is_template:
        check = plan.get("instanceCheck", {})
        if check.get("conflicts") != [] or check.get("indexed") != check.get("fetched") \
                or not isinstance(check.get("indexed"), int) or check["indexed"] < 0 \
                or check.get("instancePatches") != 0:
            raise TransformRefused("dependent-instance check incomplete, conflicting or awaiting repairs")
    result = copy.deepcopy(artifact)
    for change in plan.get("changes", []):
        path = change["path"]
        if is_template and path == "/properties/@context/required":
            result["properties"]["@context"]["required"] = copy.deepcopy(change["wrote"])
        elif not is_template and path.startswith("/@context/") and path.count("/") == 2:
            result["@context"][path.rsplit("/", 1)[1]] = copy.deepcopy(change["wrote"])
        else:
            raise TransformRefused("unsupported standard context edit")
    if only_reviewed_standard_context(artifact, result) is not None \
            or artifact_fingerprint(result) != plan.get("afterSha256"):
        raise TransformRefused("standard context candidate violates invariant or reviewed fingerprint")
    return result, copy.deepcopy(plan.get("changes", []))


def only_reviewed_standard_context(before: Any, after: Any) -> Optional[str]:
    if before.get("@type") == "https://schema.metadatacenter.org/core/Template":
        old = value_at(before, "/properties/@context/required")
        new = value_at(after, "/properties/@context/required")
        if not isinstance(old, list) or not isinstance(new, list) or new[:len(old)] != old:
            return "/properties/@context/required"
        added = new[len(old):]
        if len(set(new)) != len(new) or any(name not in STANDARD_CONTEXT_VALUES for name in added):
            return "/properties/@context/required"
        expected = copy.deepcopy(before)
        expected["properties"]["@context"]["required"] = new
        return next((p for p, _, _ in differences(expected, after)), None)
    for path, old, new in differences(before, after):
        parts = path.split("/")
        if len(parts) != 3 or parts[1] != "@context" or parts[2] not in STANDARD_CONTEXT_VALUES \
                or old is not ABSENT or not json_equal(new, STANDARD_CONTEXT_VALUES[parts[2]]):
            return path or "/"
    return None


SCHEMA_CONTEXT_REMOVAL_PLANS: dict[str, Any] = {}
STATIC_CONTEXT_TYPES = {
    **CONTEXT_OBJECT_DATATYPES, "skos:prefLabel": "xsd:string", "skos:altLabel": "xsd:string",
}
REMOVABLE_SCHEMA_PREFIXES = {
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "openminds": "https://openminds.om-i.org/vocab/",
}


def schema_prefix_is_used(node: Any, prefix: str, root: bool = True) -> bool:
    """Conservatively keep prefixes referenced by keys or strings; respect nested context bindings."""
    if isinstance(node, dict):
        context = node.get("@context")
        if not root and isinstance(context, dict) and prefix in context:
            return False
        schema = node.get("@type") in SCHEMA_CONTEXT_TYPES if isinstance(node.get("@type"), str) else False
        # JSON Schema property names and required entries describe instance syntax; they do not
        # use this schema artifact's JSON-LD prefix bindings. Actual child artifacts do inherit it.
        excluded = {"@context", "properties", "required"} if schema else {"@context"}
        return any(key.startswith(prefix + ":") or schema_prefix_is_used(value, prefix, False)
                   for key, value in node.items() if key not in excluded) \
            or (schema and any(schema_prefix_is_used(child, prefix, False)
                               for _, child, _ in container_children(node))) \
            or (isinstance(context, dict) and any(schema_prefix_is_used(v, prefix, False)
                                                for k, v in context.items() if k != prefix))
    if isinstance(node, list):
        return any(schema_prefix_is_used(value, prefix, False) for value in node)
    return isinstance(node, str) and prefix + ":" in node


def only_removed_extra_schema_context(before: Any, after: Any) -> Optional[str]:
    nodes = dict(schema_context_nodes(before))
    for path, old, new in differences(before, after):
        if "/@context/" not in path or new is not ABSENT:
            return path or "/"
        parent, term = path.rsplit("/@context/", 1)
        node = nodes.get(parent)
        if node is None or "/" in term:
            return path
        term = term.replace("~1", "/").replace("~0", "~")
        kind = node.get("@type")
        if kind == STATIC_AT_TYPE and term in STATIC_CONTEXT_TYPES \
                and json_equal(old, {"@type": STATIC_CONTEXT_TYPES[term]}):
            continue
        permitted = term == "openminds" or (term == "xsd" and kind == STATIC_AT_TYPE) \
            or (term == "skos" and kind in (STATIC_AT_TYPE, "https://schema.metadatacenter.org/core/Template"))
        candidate = value_at(after, parent) if parent else after
        if not permitted or old != REMOVABLE_SCHEMA_PREFIXES.get(term) \
                or schema_prefix_is_used(candidate, term):
            return path
    return None


def remove_reviewed_extra_schema_context(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    plan = SCHEMA_CONTEXT_REMOVAL_PLANS.get(artifact.get("@id")) if isinstance(artifact, dict) else None
    if not isinstance(plan, dict):
        raise TransformRefused("no Java-reviewed schema context removal plan")
    if artifact_fingerprint(artifact) == plan.get("afterSha256"):
        return copy.deepcopy(artifact), []
    if artifact_fingerprint(artifact) != plan.get("beforeSha256"):
        raise TransformRefused("schema changed since context review")
    result = copy.deepcopy(artifact)
    for change in plan.get("changes", []):
        path = change["path"]
        if "/@context/" not in path:
            raise TransformRefused("not a schema-context removal")
        parent, key = path.rsplit("/", 1)
        del value_at(result, parent)[key.replace("~1", "/").replace("~0", "~")]
    if only_removed_extra_schema_context(artifact, result) is not None \
            or artifact_fingerprint(result) != plan.get("afterSha256"):
        raise TransformRefused("schema context removal violates its invariant or reviewed hash")
    return result, copy.deepcopy(plan.get("changes", []))


CSV2CEDAR_CREATOR = "https://metadatacenter.org/users/819b3cfd-49a9-4e72-b5d5-18166366f014"
CSV2CEDAR_SIGNATURE_KEYS = frozenset({"multiValued", "schemaIdentifier", "visibility", "hidden"})
CSV2CEDAR_ARRAY_SIGNATURE_KEYS = frozenset({"multiValued", "schemaIdentifier", "visibility"})
CSV2CEDAR_VISIBILITY_VALUES = frozenset({"VISIBLE", "HIDDEN"})
TEMPLATE_AT_TYPE = "https://schema.metadatacenter.org/core/Template"
ELEMENT_AT_TYPE = "https://schema.metadatacenter.org/core/TemplateElement"


def _is_csv2cedar_origin(artifact: Any) -> bool:
    if not isinstance(artifact, dict):
        return False
    description = artifact.get("description")
    if isinstance(description, str) and ("CSV2CEDAR" in description or "cedarcsv" in description.lower()):
        return True
    return artifact.get("pav:createdBy") == CSV2CEDAR_CREATOR


def _schema_tree_has_csv2cedar_signature(node: Any) -> bool:
    if not isinstance(node, dict):
        return False
    if node.get("type") == "array" and isinstance(node.get("items"), dict):
        if any(key in node for key in CSV2CEDAR_ARRAY_SIGNATURE_KEYS):
            return True
        return _schema_tree_has_csv2cedar_signature(node["items"])
    if node.get("@type") not in SCHEMA_CONTEXT_TYPES:
        return False
    if any(key in node for key in CSV2CEDAR_SIGNATURE_KEYS):
        return True
    properties = node.get("properties")
    if isinstance(properties, dict):
        for name, _, _ in container_children(node):
            if _schema_tree_has_csv2cedar_signature(properties.get(name)):
                return True
    return False


def _csv2cedar_array_keys_to_drop(wrapper: dict) -> list[str]:
    items = wrapper.get("items")
    if wrapper.get("type") != "array" or not isinstance(items, dict):
        return []
    keys: list[str] = []
    if "multiValued" in wrapper and isinstance(wrapper["multiValued"], bool):
        keys.append("multiValued")
    if "schemaIdentifier" in wrapper and isinstance(wrapper["schemaIdentifier"], str) and (
        wrapper["schemaIdentifier"] == wrapper.get("schema:identifier")
        or wrapper["schemaIdentifier"] == items.get("schema:identifier")
    ):
        keys.append("schemaIdentifier")
    if "visibility" in wrapper and wrapper["visibility"] in CSV2CEDAR_VISIBILITY_VALUES:
        keys.append("visibility")
    if "schema:identifier" in wrapper and isinstance(wrapper["schema:identifier"], str):
        keys.append("schema:identifier")
    if "skos:altLabel" in wrapper and wrapper["skos:altLabel"] == []:
        keys.append("skos:altLabel")
    return keys


def _csv2cedar_node_keys_to_drop(node: dict) -> list[str]:
    kind = node.get("@type")
    if kind not in SCHEMA_CONTEXT_TYPES:
        return []
    keys: list[str] = []
    if "multiValued" in node and isinstance(node["multiValued"], bool):
        keys.append("multiValued")
    if "schemaIdentifier" in node and isinstance(node["schemaIdentifier"], str) \
            and node["schemaIdentifier"] == node.get("schema:identifier"):
        keys.append("schemaIdentifier")
    if "visibility" in node and node["visibility"] in CSV2CEDAR_VISIBILITY_VALUES:
        keys.append("visibility")
    if "hidden" in node and isinstance(node["hidden"], bool):
        keys.append("hidden")
    if kind in (TEMPLATE_AT_TYPE, ELEMENT_AT_TYPE) and "_valueConstraints" in node \
            and node["_valueConstraints"] == {}:
        keys.append("_valueConstraints")
    if kind == TEMPLATE_AT_TYPE:
        if "skos:prefLabel" in node and isinstance(node["skos:prefLabel"], str):
            keys.append("skos:prefLabel")
        if "skos:altLabel" in node and node["skos:altLabel"] == []:
            keys.append("skos:altLabel")
    if kind == ELEMENT_AT_TYPE and node.get("type") == "object":
        for bound in ("minItems", "maxItems"):
            value = node.get(bound)
            if bound in node and isinstance(value, int) and not isinstance(value, bool):
                keys.append(bound)
    return keys


def drop_csv2cedar_stray_keys(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove non-CEDAR top-level and array-wrapper keys emitted by CSV2CEDAR (and its copies).

    Acts only on schema artifacts created by CSV2CEDAR or carrying one of its signature keys
    (``multiValued``, ``schemaIdentifier``, ``visibility``, or top-level ``hidden``). Leaves every
    canonical CEDAR property, value constraint, provenance field and child declaration untouched.
    """
    if not isinstance(artifact, dict) or (
        artifact.get("@type") not in SCHEMA_CONTEXT_TYPES
        and not (artifact.get("type") == "array" and isinstance(artifact.get("items"), dict)
                 and artifact["items"].get("@type") in SCHEMA_CONTEXT_TYPES)
    ):
        return copy.deepcopy(artifact), []
    if not (_is_csv2cedar_origin(artifact) or _schema_tree_has_csv2cedar_signature(artifact)):
        return copy.deepcopy(artifact), []

    changes: list[dict[str, Any]] = []
    result = copy.deepcopy(artifact)

    def walk(node: Any, path: str) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "array" and isinstance(node.get("items"), dict):
            for key in _csv2cedar_array_keys_to_drop(node):
                changes.append({"path": f"{path}/{rest.json_pointer_component(key)}",
                                "replaced": node[key], "wrote": None})
                del node[key]
            walk(node["items"], f"{path}/items")
            return
        if node.get("@type") not in SCHEMA_CONTEXT_TYPES:
            return
        for key in _csv2cedar_node_keys_to_drop(node):
            changes.append({"path": f"{path}/{rest.json_pointer_component(key)}",
                            "replaced": node[key], "wrote": None})
            del node[key]
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, _, _ in container_children(node):
                walk(properties.get(name), rest.child_path(path, name))

    walk(result, "")
    return result, changes


def only_dropped_csv2cedar_stray_keys(before: Any, after: Any) -> Optional[str]:
    """The invariant: only permitted CSV2CEDAR stray keys disappeared from schema nodes/wrappers."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "/" if before != after else None
    allowed_paths: set[str] = set()
    if _is_csv2cedar_origin(before) or _schema_tree_has_csv2cedar_signature(before):
        def collect(node: Any, path: str) -> None:
            if not isinstance(node, dict):
                return
            if node.get("type") == "array" and isinstance(node.get("items"), dict):
                for key in _csv2cedar_array_keys_to_drop(node):
                    allowed_paths.add(f"{path}/{rest.json_pointer_component(key)}")
                collect(node["items"], f"{path}/items")
                return
            if node.get("@type") not in SCHEMA_CONTEXT_TYPES:
                return
            for key in _csv2cedar_node_keys_to_drop(node):
                allowed_paths.add(f"{path}/{rest.json_pointer_component(key)}")
            properties = node.get("properties")
            if isinstance(properties, dict):
                for name, _, _ in container_children(node):
                    collect(properties.get(name), rest.child_path(path, name))
        collect(before, "")

    for path, _old, new in differences(before, after):
        if new is not ABSENT or path not in allowed_paths:
            return path or "/"
    return None


LEGACY_AV_BOILERPLATE_PROPS = frozenset({"@type", "@value", "rdfs:label", "schema:isBasedOn"})


def _legacy_editor_array_keys_to_drop(wrapper: dict) -> list[str]:
    items = wrapper.get("items")
    if wrapper.get("type") != "array" or not isinstance(items, dict):
        return []
    keys: list[str] = []
    for key in ("pav:derivedFrom", "pav:previousVersion", "schema:identifier"):
        if key in wrapper and isinstance(wrapper[key], str):
            keys.append(key)
    if "schema:schemaVersion" in wrapper and isinstance(wrapper["schema:schemaVersion"], str) \
            and wrapper["schema:schemaVersion"] == items.get("schema:schemaVersion"):
        keys.append("schema:schemaVersion")
    if "skos:altLabel" in wrapper and isinstance(wrapper["skos:altLabel"], list) \
            and all(isinstance(entry, str) for entry in wrapper["skos:altLabel"]):
        keys.append("skos:altLabel")
    return keys


def _legacy_editor_node_keys_to_drop(node: dict) -> list[str]:
    kind = node.get("@type")
    if kind not in SCHEMA_CONTEXT_TYPES:
        return []
    keys: list[str] = []
    if "_tmp" in node and isinstance(node["_tmp"], dict) and set(node["_tmp"].keys()) <= {"domId"} \
            and ("domId" not in node["_tmp"] or isinstance(node["_tmp"]["domId"], str)):
        keys.append("_tmp")
    if kind == ELEMENT_AT_TYPE:
        if "_valueConstraints" in node and node["_valueConstraints"] in ({}, {"requiredValue": False}):
            keys.append("_valueConstraints")
        if node.get("type") == "object":
            for bound in ("minItems", "maxItems"):
                value = node.get(bound)
                if bound in node and isinstance(value, int) and not isinstance(value, bool):
                    keys.append(bound)
    elif kind == STATIC_AT_TYPE:
        if "required" in node and node["required"] == ["_content"]:
            keys.append("required")
        if "_valueConstraints" in node and node["_valueConstraints"] == {"requiredValue": False}:
            keys.append("_valueConstraints")
    elif kind == FIELD_AT_TYPE and node.get("type") == "string" \
            and isinstance(node.get("_ui"), dict) and node["_ui"].get("inputType") == "attribute-value":
        if "_valueConstraints" in node and node["_valueConstraints"] == {"requiredValue": False}:
            keys.append("_valueConstraints")
        if "required" in node and node["required"] == ["@value"]:
            keys.append("required")
        if "properties" in node and isinstance(node["properties"], dict) \
                and set(node["properties"].keys()) == LEGACY_AV_BOILERPLATE_PROPS:
            keys.append("properties")
    return keys


def drop_legacy_schema_editor_keys(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove unrecognised keys left on schema nodes and array wrappers by older CEDAR editors.

    Covers element/static default ``_valueConstraints``, legacy static ``required: ["_content"]``,
    Angular ``_tmp`` scratch objects, non-array element ``minItems``/``maxItems``, literal-field
    boilerplate on ``type: "string"`` attribute-value fields, and stray metadata stamped onto outer
    ``type: "array"`` wrappers. Leaves custom prefixes, ``openminds:*`` keys, and JSON Schema
    conditionals untouched.
    """
    if not isinstance(artifact, dict) or (
        artifact.get("@type") not in SCHEMA_CONTEXT_TYPES
        and not (artifact.get("type") == "array" and isinstance(artifact.get("items"), dict)
                 and artifact["items"].get("@type") in SCHEMA_CONTEXT_TYPES)
    ):
        return copy.deepcopy(artifact), []

    changes: list[dict[str, Any]] = []
    result = copy.deepcopy(artifact)

    def walk(node: Any, path: str) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "array" and isinstance(node.get("items"), dict):
            for key in _legacy_editor_array_keys_to_drop(node):
                changes.append({"path": f"{path}/{rest.json_pointer_component(key)}",
                                "replaced": node[key], "wrote": None})
                del node[key]
            walk(node["items"], f"{path}/items")
            return
        if node.get("@type") not in SCHEMA_CONTEXT_TYPES:
            return
        for key in _legacy_editor_node_keys_to_drop(node):
            changes.append({"path": f"{path}/{rest.json_pointer_component(key)}",
                            "replaced": node[key], "wrote": None})
            del node[key]
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, _, _ in container_children(node):
                walk(properties.get(name), rest.child_path(path, name))

    walk(result, "")
    return result, changes


def only_dropped_legacy_schema_editor_keys(before: Any, after: Any) -> Optional[str]:
    """The invariant: only permitted legacy editor stray keys disappeared from schema nodes/wrappers."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "/" if before != after else None
    allowed_paths: set[str] = set()

    def collect(node: Any, path: str) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "array" and isinstance(node.get("items"), dict):
            for key in _legacy_editor_array_keys_to_drop(node):
                allowed_paths.add(f"{path}/{rest.json_pointer_component(key)}")
            collect(node["items"], f"{path}/items")
            return
        if node.get("@type") not in SCHEMA_CONTEXT_TYPES:
            return
        for key in _legacy_editor_node_keys_to_drop(node):
            allowed_paths.add(f"{path}/{rest.json_pointer_component(key)}")
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, _, _ in container_children(node):
                collect(properties.get(name), rest.child_path(path, name))

    collect(before, "")
    for path, _old, new in differences(before, after):
        if new is not ABSENT or path not in allowed_paths:
            return path or "/"
    return None


OPENMINDS_PREFIX = "openminds"
OPENMINDS_NAMESPACE = "https://openminds.om-i.org/vocab/"
OPENMINDS_KEYS = frozenset({
    "openminds:generatedAt",
    "openminds:schemaVersion",
    "openminds:sourceType",
    "openminds:termMappings",
})
DRAFT07_CONDITIONAL_KEYS = frozenset({"if", "then", "dependentRequired"})
TEMPLATE_UNUSED_SKOS_CTX_KEYS = frozenset({"skos", "skos:prefLabel", "skos:altLabel"})
REJECTED_TERM_DEFAULTS: dict[str, list[str]] = {}


def _noncedar_extension_paths(artifact: Any) -> set[str]:
    allowed: set[str] = set()

    def collect(node: Any, path: str) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "array" and isinstance(node.get("items"), dict):
            collect(node["items"], f"{path}/items")
            return
        kind = node.get("@type")
        if kind not in SCHEMA_CONTEXT_TYPES:
            return
        for key in OPENMINDS_KEYS:
            if key in node:
                allowed.add(f"{path}/{rest.json_pointer_component(key)}")
        if kind == TEMPLATE_AT_TYPE:
            for key in DRAFT07_CONDITIONAL_KEYS:
                if key in node:
                    allowed.add(f"{path}/{rest.json_pointer_component(key)}")
        ctx = node.get("@context")
        if isinstance(ctx, dict):
            if ctx.get(OPENMINDS_PREFIX) == OPENMINDS_NAMESPACE:
                allowed.add(f"{path}/@context/{OPENMINDS_PREFIX}")
            if kind == TEMPLATE_AT_TYPE and "skos:prefLabel" not in node and "skos:altLabel" not in node:
                if ctx.get("skos") == "http://www.w3.org/2004/02/skos/core#":
                    allowed.add(f"{path}/@context/skos")
                if ctx.get("skos:prefLabel") == "http://www.w3.org/2004/02/skos/core#prefLabel":
                    allowed.add(f"{path}/@context/skos:prefLabel")
                if ctx.get("skos:altLabel") == "http://www.w3.org/2004/02/skos/core#altLabel":
                    allowed.add(f"{path}/@context/skos:altLabel")
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, _, _ in container_children(node):
                collect(properties.get(name), rest.child_path(path, name))

    collect(artifact, "")
    return allowed


def drop_noncedar_schema_extensions(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove non-CEDAR openminds:* extensions, Draft-07 if/then/dependentRequired, and unused template skos context."""
    if not isinstance(artifact, dict) or artifact.get("@type") not in SCHEMA_CONTEXT_TYPES:
        return copy.deepcopy(artifact), []
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    for path in sorted(_noncedar_extension_paths(artifact)):
        parent_path, encoded_key = path.rsplit("/", 1)
        key = encoded_key.replace("~1", "/").replace("~0", "~")
        container = result if not parent_path else value_at(result, parent_path)
        if isinstance(container, dict) and key in container:
            changes.append({"path": path, "replaced": container[key], "wrote": None})
            del container[key]
    return result, changes


def only_dropped_noncedar_schema_extensions(before: Any, after: Any) -> Optional[str]:
    """The invariant: only openminds extensions, Draft-07 conditionals, or unused template skos context went."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "/" if before != after else None
    allowed = _noncedar_extension_paths(before)
    for path, _old, new in differences(before, after):
        if new is not ABSENT or path not in allowed:
            return path or "/"
    return None


def _allowed_rejected_default_paths(artifact: Any) -> set[str]:
    if not isinstance(artifact, dict):
        return set()
    listed = REJECTED_TERM_DEFAULTS.get(artifact.get("@id"))
    if not isinstance(listed, list):
        return set()
    allowed: set[str] = set()
    for path in listed:
        if not isinstance(path, str) or not path.endswith("/_valueConstraints/defaultValue"):
            continue
        try:
            current = value_at(artifact, path)
        except (KeyError, IndexError, TypeError):
            continue
        if isinstance(current, dict) and isinstance(current.get("termUri"), str):
            allowed.add(path)
    return allowed


def drop_rejected_term_defaults(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove server-rejected controlled-term defaultValue entries named by --rejected-term-defaults."""
    if not isinstance(artifact, dict):
        return copy.deepcopy(artifact), []
    if artifact.get("@id") not in REJECTED_TERM_DEFAULTS:
        raise TransformRefused("artifact is not listed in --rejected-term-defaults")
    result = copy.deepcopy(artifact)
    changes: list[dict[str, Any]] = []
    for path in sorted(_allowed_rejected_default_paths(artifact)):
        parent_path, key = path.rsplit("/", 1)
        container = value_at(result, parent_path)
        if isinstance(container, dict) and key in container:
            changes.append({"path": path, "replaced": container[key], "wrote": None})
            del container[key]
    return result, changes


def only_dropped_rejected_term_defaults(before: Any, after: Any) -> Optional[str]:
    """The invariant: only approved controlled-term defaultValue entries disappeared."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "/" if before != after else None
    allowed = _allowed_rejected_default_paths(before)
    for path, _old, new in differences(before, after):
        if new is not ABSENT or path not in allowed:
            return path or "/"
    return None


STANDALONE_IRI_PATTERN = re.compile(
    r"^(?:https?://[^/?#]+|(?!https?:)[a-z][a-z0-9+.-]*:/|urn:[^/?#]|mailto:[^@]+@.+|"
    r"did:[a-z0-9]+:.+|doi:10\.[0-9]+/.+|tag:[^,]+,[0-9]{4}[^:]*:.+|tel:\+[0-9]|data:[^,]*,)",
    re.IGNORECASE,
)

REVIEWED_CURIE_ID_EXPANSIONS = {
    "EPSG:4326": "http://www.opengis.net/def/crs/EPSG/0/4326",
    "HP:123": "http://purl.obolibrary.org/obo/HP_0000123",
    "HP:234": "http://purl.obolibrary.org/obo/HP_0000234",
    "HP:456": "http://purl.obolibrary.org/obo/HP_0000456",
    "HP:1234": "http://purl.obolibrary.org/obo/HP_0001234",
}


def drop_constraint_actions(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove retired _valueConstraints.actions arrays from every schema field."""
    result = copy.deepcopy(artifact)
    changes = []
    for path, node in schema_context_nodes(result):
        constraints = node.get("_valueConstraints")
        if isinstance(constraints, dict) and "actions" in constraints:
            removed = constraints.pop("actions")
            changes.append({"path": path + "/_valueConstraints/actions", "replaced": removed, "wrote": None})
    return result, changes


def only_dropped_constraint_actions(before: Any, after: Any) -> Optional[str]:
    allowed = {
        path + "/_valueConstraints/actions"
        for path, node in schema_context_nodes(before)
        if isinstance(node.get("_valueConstraints"), dict) and "actions" in node["_valueConstraints"]
    }
    for path, _old, new in differences(before, after):
        if path not in allowed or new is not ABSENT:
            return path or "/"
    return None


def drop_value_recommendation(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove retired _ui.valueRecommendationEnabled flags from every schema field."""
    result = copy.deepcopy(artifact)
    changes = []
    for path, node in schema_context_nodes(result):
        ui = node.get("_ui")
        if isinstance(ui, dict) and "valueRecommendationEnabled" in ui:
            removed = ui.pop("valueRecommendationEnabled")
            changes.append({"path": path + "/_ui/valueRecommendationEnabled", "replaced": removed, "wrote": None})
    return result, changes


def only_dropped_value_recommendation(before: Any, after: Any) -> Optional[str]:
    allowed = {
        path + "/_ui/valueRecommendationEnabled"
        for path, node in schema_context_nodes(before)
        if isinstance(node.get("_ui"), dict) and "valueRecommendationEnabled" in node["_ui"]
    }
    for path, _old, new in differences(before, after):
        if path not in allowed or new is not ABSENT:
            return path or "/"
    return None


def drop_empty_default_and_regex(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Remove empty-string defaultValue and regex keys from every schema field."""
    result = copy.deepcopy(artifact)
    changes = []
    for path, node in schema_context_nodes(result):
        constraints = node.get("_valueConstraints")
        if not isinstance(constraints, dict):
            continue
        for key in ("defaultValue", "regex"):
            if constraints.get(key) == "":
                constraints.pop(key)
                changes.append({"path": f"{path}/_valueConstraints/{key}", "replaced": "", "wrote": None})
    return result, changes


def only_dropped_empty_default_and_regex(before: Any, after: Any) -> Optional[str]:
    allowed = set()
    for path, node in schema_context_nodes(before):
        constraints = node.get("_valueConstraints")
        if not isinstance(constraints, dict):
            continue
        for key in ("defaultValue", "regex"):
            if constraints.get(key) == "":
                allowed.add(f"{path}/_valueConstraints/{key}")
    for path, old, new in differences(before, after):
        if path not in allowed or old != "" or new is not ABSENT:
            return path or "/"
    return None


def _has_invalid_static_image_content(node: Any) -> bool:
    if not isinstance(node, dict):
        return False
    ui = node.get("_ui")
    if not isinstance(ui, dict) or ui.get("inputType") != "image":
        return False
    content = ui.get("_content")
    return isinstance(content, str) and content != "" and not STANDALONE_IRI_PATTERN.match(content)


def clear_invalid_static_image_content(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Clear non-standalone static-image _content URLs to null so the required key remains schema-valid."""
    result = copy.deepcopy(artifact)
    changes = []
    for path, node in schema_context_nodes(result):
        if _has_invalid_static_image_content(node):
            old = node["_ui"]["_content"]
            node["_ui"]["_content"] = None
            changes.append({"path": path + "/_ui/_content", "replaced": old, "wrote": None})
    return result, changes


def only_cleared_invalid_static_image_content(before: Any, after: Any) -> Optional[str]:
    allowed = {
        path + "/_ui/_content"
        for path, node in schema_context_nodes(before)
        if _has_invalid_static_image_content(node)
    }
    for path, _old, new in differences(before, after):
        if path not in allowed or new is not None:
            return path or "/"
    return None


def expand_reviewed_curie_ids(artifact: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Expand reviewed CURIE @id values in stored instance answers to full standalone IRIs."""
    result = copy.deepcopy(artifact)
    changes = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            current = node.get(AT_ID)
            if isinstance(current, str) and current in REVIEWED_CURIE_ID_EXPANSIONS:
                expanded = REVIEWED_CURIE_ID_EXPANSIONS[current]
                node[AT_ID] = expanded
                changes.append({"path": f"{path}/{AT_ID}", "replaced": current, "wrote": expanded})
            for key, value in node.items():
                if key in ("@context", "_annotations"):
                    continue
                walk(value, f"{path}/{rest.json_pointer_component(key)}")
        elif isinstance(node, list):
            for index, item in enumerate(node):
                walk(item, f"{path}/{index}")

    walk(result, "")
    return result, changes


def only_expanded_reviewed_curie_ids(before: Any, after: Any) -> Optional[str]:
    for path, old, new in differences(before, after):
        if not path.endswith("/@id") or REVIEWED_CURIE_ID_EXPANSIONS.get(old) != new:
            return path or "/"
    return None


# The repairs that delete something a person entered, and so apply only under --allow-value-deletion
# with an explicit --only-ids scope.
VALUE_DELETING_REPAIRS = {"drop-undeclared-keys", "drop-term-field-text", "drop-unlisted-term-class",
                          "drop-stamped-class-list", "drop-text-beside-term", "apply-reviewed-instance-mapping",
                          "cut-link-at-quotation-mark", "choose-reviewed-joined-link",
                          "drop-rejected-term-defaults", "drop-constraint-actions",
                          "clear-invalid-static-image-content", "expand-reviewed-curie-ids"}

REPAIRS = {
    "drop-constraint-actions": Repair(
        name="drop-constraint-actions", condition="constraint-actions",
        summary="remove retired _valueConstraints.actions arrays from schema fields",
        transform=drop_constraint_actions, invariant=only_dropped_constraint_actions,
    ),
    "drop-value-recommendation": Repair(
        name="drop-value-recommendation", condition="value-recommendation-enabled",
        summary="remove retired _ui.valueRecommendationEnabled flags from schema fields",
        transform=drop_value_recommendation, invariant=only_dropped_value_recommendation,
    ),
    "drop-empty-default-and-regex": Repair(
        name="drop-empty-default-and-regex", condition="empty-default-or-regex",
        summary="remove empty-string defaultValue and regex keys from schema fields",
        transform=drop_empty_default_and_regex, invariant=only_dropped_empty_default_and_regex,
    ),
    "clear-invalid-static-image-content": Repair(
        name="clear-invalid-static-image-content", condition="invalid-static-image-content",
        summary="clear non-standalone static-image _content values to null",
        transform=clear_invalid_static_image_content, invariant=only_cleared_invalid_static_image_content,
    ),
    "expand-reviewed-curie-ids": Repair(
        name="expand-reviewed-curie-ids", condition="curie-instance-id",
        summary="expand reviewed CURIE answer @id values to full standalone IRIs",
        transform=expand_reviewed_curie_ids, invariant=only_expanded_reviewed_curie_ids,
    ),
    "drop-noncedar-schema-extensions": Repair(
        name="drop-noncedar-schema-extensions", condition="noncedar-schema-extensions",
        summary="remove non-CEDAR openminds extensions, Draft-07 if/then/dependentRequired, and unused template skos context",
        transform=drop_noncedar_schema_extensions, invariant=only_dropped_noncedar_schema_extensions,
    ),
    "drop-rejected-term-defaults": Repair(
        name="drop-rejected-term-defaults", condition="rejected-term-defaults",
        summary="remove controlled-term defaultValue entries rejected by server controlledTermMembership checks",
        transform=drop_rejected_term_defaults, invariant=only_dropped_rejected_term_defaults,
    ),
    "drop-legacy-schema-editor-keys": Repair(
        name="drop-legacy-schema-editor-keys", condition="legacy-schema-editor-keys",
        summary="remove unrecognised keys left on schema nodes and array wrappers by older CEDAR editors",
        transform=drop_legacy_schema_editor_keys, invariant=only_dropped_legacy_schema_editor_keys,
    ),
    "drop-csv2cedar-stray-keys": Repair(
        name="drop-csv2cedar-stray-keys", condition="csv2cedar-stray-keys",
        summary="remove non-CEDAR top-level and array-wrapper keys emitted by CSV2CEDAR and its copies",
        transform=drop_csv2cedar_stray_keys, invariant=only_dropped_csv2cedar_stray_keys,
    ),
    "remove-reviewed-extra-schema-context": Repair(
        name="remove-reviewed-extra-schema-context", condition="extra-schema-context",
        summary="remove Java-confirmed extra schema-context datatype mappings and unused prefixes",
        transform=remove_reviewed_extra_schema_context, invariant=only_removed_extra_schema_context,
    ),
    "repair-unambiguous-instance-structure": Repair(
        name="repair-unambiguous-instance-structure", condition="",
        summary="remove dangling blank attribute references, match whitespace renames by IRI, and mint empty element IDs",
        transform=repair_unambiguous_instance_structure, invariant=only_unambiguous_instance_structure,
        needs_template=True,
    ),
    "complete-reviewed-standard-context": Repair(
        name="complete-reviewed-standard-context", condition="missing-standard-context",
        summary="add reviewed missing standard instance mappings or template context requirements",
        transform=apply_reviewed_standard_context, invariant=only_reviewed_standard_context,
    ),
    "rename-reserved-child": Repair(
        name="rename-reserved-child", condition="reserved-child-name",
        summary="rename the approved reserved field children, preserving each property IRI and field content",
        transform=rename_reserved_child, invariant=only_renamed_reserved_child,
    ),
    "drop-orphan-literal-actions": Repair(
        name="drop-orphan-literal-actions", condition="orphan-literal-actions",
        summary="remove approved orphan vocabulary actions from literal fields without active vocabularies",
        transform=drop_orphan_literal_actions, invariant=only_dropped_orphan_literal_actions,
    ),
    "restore-null-standard-context": Repair(
        name="restore-null-standard-context", condition="null-standard-context",
        summary="restore approved null metadata context definitions from the template's canonical datatypes",
        transform=restore_null_standard_context, invariant=only_restored_null_standard_context,
        needs_template=True,
    ),
    "complete-reviewed-context-object-types": Repair(
        name="complete-reviewed-context-object-types", condition="missing-context-object-type",
        summary="add Java's missing object type to standard instance-context term schemas after instance checks",
        transform=complete_reviewed_context_object_types, invariant=only_completed_context_object_types,
    ),
    "apply-reviewed-schema-shapes": Repair(
        name="apply-reviewed-schema-shapes", condition="reviewed-schema-shapes",
        summary="allow null identifiers and remove undeclared UI-order entries as confirmed by Java",
        transform=apply_reviewed_schema_shapes, invariant=only_reviewed_schema_shapes,
    ),
    "drop-reviewed-required-entries": Repair(
        name="drop-reviewed-required-entries", condition="unexpected-parent-required",
        summary="remove Java-reviewed legacy parent requirements without changing properties or values",
        transform=drop_reviewed_required_entries, invariant=only_dropped_reviewed_required_entries,
    ),
    "complete-schema-bibo-context": Repair(
        name="complete-schema-bibo-context", condition="schema-bibo-context-missing",
        summary="add Java's bibo prefix to existing schema contexts that omit it",
        transform=complete_schema_bibo_context, invariant=only_added_schema_bibo_context,
    ),
    "compact-blank-occurrences": Repair(
        name="compact-blank-occurrences", condition="",
        summary="put a multi-instance field's values first so the stored order is the order a round trip returns",
        transform=compact_blank_occurrences, invariant=only_compacted_blank_occurrences,
        needs_template=True,
    ),
    "normalize-instance-orcid-spacing": Repair(
        name="normalize-instance-orcid-spacing", condition="",
        summary="remove accidental whitespace around an ORCID iD without changing the identifier",
        transform=normalize_instance_orcid_spacing, invariant=only_normalized_orcid_spacing,
        needs_template=True, error_pattern=r".*valid URI.*",
    ),
    "prefix-bare-orcid": Repair(
        name="prefix-bare-orcid", condition="",
        summary="write a bare ORCID iD in an ORCID field as its https://orcid.org/ IRI",
        transform=prefix_bare_orcid, invariant=only_prefixed_bare_orcids,
        needs_template=True, error_pattern=r".*valid absolute IRI.*",
    ),
    "drop-empty-undeclared-instance-keys": Repair(
        name="drop-empty-undeclared-instance-keys", condition="",
        summary="remove undeclared empty slots without deleting entered values",
        transform=drop_empty_undeclared_keys, invariant=only_dropped_empty_undeclared_keys,
        needs_template=True, error_pattern=UNDECLARED_KEY_ERROR,
    ),
    "drop-unused-instance-context": Repair(
        name="drop-unused-instance-context", condition="",
        summary="remove undeclared context mappings with no references in their scope",
        transform=drop_unused_instance_context, invariant=only_dropped_unused_context,
        needs_template=True, error_pattern=UNDECLARED_KEY_ERROR,
    ),
    "drop-orphan-instance-context": Repair(
        name="drop-orphan-instance-context", condition="",
        summary="remove context mappings the template declares for no child, with no references in their scope",
        transform=drop_orphan_instance_context, invariant=only_dropped_orphan_context,
        needs_template=True, error_pattern=UNDECLARED_KEY_ERROR,
    ),
    "complete-empty-literal": Repair(
        name="complete-empty-literal", condition="",
        summary="state explicit null in otherwise empty nullable literal slots",
        transform=complete_empty_literal, invariant=only_completed_empty_literals,
        needs_template=True, error_pattern=MISSING_CHILD_ERROR,
    ),
    "clear-standalone-requirement": Repair(
        name="clear-standalone-requirement",
        condition="standalone-field-requirement",
        summary="clear the requirement and recommendation a field written on its own states, which only a parent states",
        transform=clear_standalone_requirement,
        invariant=only_cleared_standalone_requirement,
    ),
    "nest-annotations-context": Repair(
        name="nest-annotations-context",
        condition="",
        summary="map _annotations to @nest in the @context of every node whose annotations it does not nest",
        transform=nest_annotations_context,
        invariant=only_nested_annotations_context,
        error_pattern=NEST_ANNOTATIONS_ERROR,
    ),
    "empty-derived-from": Repair(
        name="empty-derived-from",
        condition="derived-from-empty",
        summary="delete every pav:derivedFrom whose value is the empty string",
        transform=strip_empty_derived_from,
        invariant=only_removed_empty_derived_from,
    ),
    "drop-schema-keys-from-instance": Repair(
        name="drop-schema-keys-from-instance",
        condition="schema-only-key-on-instance",
        summary="remove artifact-level keys an instance may not carry",
        transform=drop_schema_keys_from_instance,
        invariant=only_dropped_schema_keys,
        needs_template=True,
        error_pattern=SCHEMA_ONLY_KEY_ERROR,
    ),
    "drop-superseded-instance-keys": Repair(
        name="drop-superseded-instance-keys",
        condition="",
        summary="remove an instance key the template dropped whose value it carries elsewhere",
        transform=drop_superseded_instance_keys,
        invariant=only_dropped_superseded_keys,
        needs_template=True,
        error_pattern=UNDECLARED_KEY_ERROR,
    ),
    "repeat-template-child": Repair(
        name="repeat-template-child",
        condition="",
        summary="make a template child its plan names repeat, wrapping its schema in a list",
        transform=repeat_template_child,
        invariant=only_repeated_template_children,
    ),
    "apply-reviewed-instance-mapping": Repair(
        name="apply-reviewed-instance-mapping",
        condition="",
        summary="rebuild an instance in its template's current structure, moving and dropping values as its reviewed plan says",
        transform=apply_reviewed_instance_mapping,
        invariant=only_reviewed_instance_mapping,
        needs_template=True,
    ),
    "rename-instance-keys": Repair(
        name="rename-instance-keys",
        condition="",
        summary="carry an instance's values over to the names its template now declares",
        transform=rename_instance_keys,
        invariant=only_renamed_instance_keys,
        needs_template=True,
        error_pattern=UNDECLARED_KEY_ERROR,
    ),
    "stamp-instance-value-type": Repair(
        name="stamp-instance-value-type",
        condition="",
        summary="give a typed literal the datatype its field declares",
        transform=stamp_instance_value_type,
        invariant=only_stamped_value_types,
        needs_template=True,
        error_pattern=MISSING_CHILD_ERROR,
    ),
    "stamp-empty-value-type": Repair(
        name="stamp-empty-value-type",
        condition="",
        summary="give an empty numeric or temporal value the datatype its field declares",
        transform=stamp_empty_value_type,
        invariant=only_stamped_empty_value_types,
        needs_template=True,
        error_pattern=MISSING_CHILD_ERROR,
    ),
    "complete-required-label": Repair(
        name="complete-required-label",
        condition="",
        summary='state "rdfs:label": null where a field requires the key and admits null',
        transform=complete_required_label,
        invariant=only_completed_required_labels,
        needs_template=True,
    ),
    "drop-literal-label-demand": Repair(
        name="drop-literal-label-demand",
        condition="",
        summary="take rdfs:label out of the keys a literal field's value must carry",
        transform=drop_literal_label_demand,
        invariant=only_dropped_literal_label_demands,
    ),
    "drop-iri-label-demand": Repair(
        name="drop-iri-label-demand",
        condition="",
        summary="remove the required of an IRI field that demands rdfs:label, so an unanswered {} is accepted",
        transform=drop_iri_label_demand,
        invariant=only_dropped_iri_label_demands,
    ),
    "drop-mixed-field-label-demand": Repair(
        name="drop-mixed-field-label-demand",
        condition="",
        summary="take rdfs:label out of the keys a field declaring both @value and @id demands",
        transform=drop_mixed_field_label_demand,
        invariant=only_dropped_mixed_field_label_demands,
    ),
    "drop-null-literal-label": Repair(
        name="drop-null-literal-label",
        condition="",
        summary="remove a null rdfs:label from a literal value whose field does not demand one",
        transform=drop_null_literal_label,
        invariant=only_dropped_null_literal_labels,
        needs_template=True,
    ),
    "drop-null-iri": Repair(
        name="drop-null-iri",
        condition="",
        summary="take a null or empty @id out of an IRI field's value, keeping anything beside it",
        transform=drop_null_iri,
        invariant=only_dropped_null_iris,
        needs_template=True,
    ),
    "drop-undeclared-keys": Repair(
        name="drop-undeclared-keys",
        condition="",
        summary="remove, at every depth, every undeclared key and its mapping, entered values included",
        transform=drop_undeclared_keys,
        invariant=only_dropped_undeclared_keys,
        needs_template=True,
    ),
    "type-choice-value-as-text": Repair(
        name="type-choice-value-as-text",
        condition="",
        summary="type a legacy choice field's @value as the text or null the model reads",
        transform=type_choice_value_as_text,
        invariant=only_typed_choice_values_as_text,
    ),
    "drop-shadowed-instance-context": Repair(
        name="drop-shadowed-instance-context",
        condition="",
        summary="remove an undeclared context term whose only uses are mapped again where they occur",
        transform=drop_shadowed_instance_context,
        invariant=only_dropped_shadowed_context,
        needs_template=True,
    ),
    "state-creator-from-graph": Repair(
        name="state-creator-from-graph",
        condition="",
        summary="state the creator the graph records in a document that names none",
        transform=state_creator_from_graph,
        invariant=only_stated_graph_creator,
    ),
    "allow-iri-notation": Repair(
        name="allow-iri-notation",
        condition="",
        summary="declare skos:notation in any IRI field's value schema, as both libraries write it",
        transform=allow_iri_notation,
        invariant=only_allowed_iri_notations,
    ),
    "allow-term-notation": Repair(
        name="allow-term-notation",
        condition="",
        summary="declare skos:notation in a controlled-term field's value schema, as the model writes it",
        transform=allow_term_notation,
        invariant=only_allowed_term_notations,
    ),
    "state-created-date-from-graph": Repair(
        name="state-created-date-from-graph",
        condition="",
        summary="write pav:createdOn as the graph records it, where the graph's is exactly one second later",
        transform=state_created_date_from_graph,
        invariant=only_stated_graph_created_date,
    ),
    "state-dates-from-graph": Repair(
        name="state-dates-from-graph",
        condition="",
        summary="write pav:createdOn and pav:lastUpdatedOn as the graph records them, each where the graph's "
                "is exactly one second later",
        transform=state_dates_from_graph,
        invariant=only_stated_graph_dates,
    ),
    "state-provenance-from-graph": Repair(
        name="state-provenance-from-graph",
        condition="",
        summary="write pav:createdOn, pav:createdBy, pav:lastUpdatedOn and oslc:modifiedBy as the graph "
                "records them, where the document states another value or none",
        transform=state_provenance_from_graph,
        invariant=only_stated_graph_provenance,
    ),
    "allow-blank-optional-iri": Repair(
        name="allow-blank-optional-iri",
        condition="",
        summary="remove the required list from an optional IRI field's value schema, so a blank value is accepted",
        transform=allow_blank_optional_iri,
        invariant=only_allowed_blank_optional_iris,
    ),
    "restate-user-iris-in-current-form": Repair(
        name="restate-user-iris-in-current-form",
        condition="",
        summary="write every legacy .net creator and modifier IRI, at every depth, in the current form",
        transform=restate_user_iris_in_current_form,
        invariant=only_restated_user_iris,
    ),
    "restate-modifier-in-current-form": Repair(
        name="restate-modifier-in-current-form",
        condition="",
        summary="write a legacy .net modifier IRI in the current form the graph already holds",
        transform=restate_modifier_in_current_form,
        invariant=only_restated_modifier,
    ),
    "drop-term-field-text": Repair(
        name="drop-term-field-text",
        condition="",
        summary="empty a term field holding only typed text, deleting the text",
        transform=drop_term_field_text,
        invariant=only_dropped_term_field_text,
        needs_template=True,
    ),
    "settle-context-openness": Repair(
        name="settle-context-openness",
        condition="",
        summary="make each container's @context admit further IRIs exactly when it has an attribute-value child",
        transform=settle_context_openness,
        invariant=only_settled_context_openness,
    ),
    "write-date-at-midnight": Repair(
        name="write-date-at-midnight",
        condition="",
        summary="write a bare date in a dateTime field as that day's midnight UTC, assuming the time",
        transform=write_date_at_midnight,
        invariant=only_wrote_dates_at_midnight,
        needs_template=True,
    ),
    "drop-text-beside-term": Repair(
        name="drop-text-beside-term",
        condition="",
        summary="take out of a term value a typed text that differs from the chosen term's label",
        transform=drop_text_beside_term,
        invariant=only_dropped_text_beside_terms,
        needs_template=True,
    ),
    "encode-link-spaces": Repair(
        name="encode-link-spaces",
        condition="",
        summary="write the spaces inside a link field's address as %20",
        transform=encode_link_spaces,
        invariant=only_encoded_link_spaces,
        needs_template=True,
    ),
    "cut-link-at-quotation-mark": Repair(
        name="cut-link-at-quotation-mark", condition="",
        summary="cut a link's address at the quotation mark that ends a URL pasted with words after it",
        transform=cut_link_at_quotation_mark, invariant=only_cut_links, needs_template=True,
    ),
    "split-joined-links": Repair(
        name="split-joined-links", condition="",
        summary="give each address a repeating link field's entry joins with semicolons an entry of its own",
        transform=split_joined_links, invariant=only_split_joined_links, needs_template=True,
    ),
    "choose-reviewed-joined-link": Repair(
        name="choose-reviewed-joined-link", condition="",
        summary="keep the reviewed address in a single link field that joins several with semicolons",
        transform=choose_reviewed_joined_link, invariant=only_chosen_joined_links, needs_template=True,
    ),
    "drop-stamped-class-list": Repair(
        name="drop-stamped-class-list",
        condition="",
        summary="take out of a field value the list of classes the 2017 editor stamped as its @type",
        transform=drop_stamped_class_list,
        invariant=only_dropped_stamped_class_lists,
        needs_template=True,
    ),
    "drop-unlisted-term-class": Repair(
        name="drop-unlisted-term-class",
        condition="",
        summary="take out of a term value an @type naming a class its field's schema does not list",
        transform=drop_unlisted_term_class,
        invariant=only_dropped_unlisted_term_classes,
        needs_template=True,
    ),
    "drop-minted-annotation-id": Repair(
        name="drop-minted-annotation-id",
        condition="",
        summary="take out of _annotations the element-occurrence @id the server minted there before 2024-08-27",
        transform=drop_minted_annotation_id,
        invariant=only_dropped_minted_annotation_id,
    ),
    "drop-null-instance-type": Repair(
        name="drop-null-instance-type",
        condition="",
        summary="remove an instance's root @type stated as null",
        transform=drop_null_instance_type,
        invariant=only_dropped_null_instance_type,
    ),
    "drop-unfilled-undeclared-keys": Repair(
        name="drop-unfilled-undeclared-keys",
        condition="",
        summary="remove, at every depth, an undeclared key that holds nothing entered, with its mapping",
        transform=drop_unfilled_undeclared_keys,
        invariant=only_dropped_unfilled_undeclared_keys,
        needs_template=True,
    ),
    "empty-import-placeholders": Repair(
        name="empty-import-placeholders",
        condition="",
        summary="write the DataCite locations an import left in place of values as empty values",
        transform=empty_import_placeholders,
        invariant=only_emptied_import_placeholders,
        needs_template=True,
        error_pattern=None,
    ),
    "write-date-as-iso": Repair(
        name="write-date-as-iso",
        condition="",
        summary="write a date field's spelling of a date as the ISO date it names",
        transform=write_date_as_iso,
        invariant=only_dates_written_as_iso,
        needs_template=True,
        error_pattern=NOT_A_DATE_ERROR,
    ),
    "restamp-declared-value-type": Repair(
        name="restamp-declared-value-type",
        condition="",
        summary="narrow a stated datatype to the declared one, where the value already is one",
        transform=restamp_declared_value_type,
        invariant=only_restamped_value_types,
        needs_template=True,
        error_pattern=DATATYPE_MISMATCH_ERROR,
    ),
    "write-link-as-iri": Repair(
        name="write-link-as-iri",
        condition="",
        summary="write a link's bare ORCID, DOI, www. address or e-mail address as the IRI it names",
        transform=write_link_as_iri,
        invariant=only_links_written_as_iris,
        needs_template=True,
        error_pattern=NOT_AN_ABSOLUTE_IRI_ERROR,
    ),
    "empty-placeholder-value": Repair(
        name="empty-placeholder-value",
        condition="",
        summary="write a placeholder word in a date, number or link field as the empty value it stands for",
        transform=empty_placeholder_value,
        invariant=only_emptied_placeholders,
        needs_template=True,
        error_pattern=NOT_A_VALUE_ERROR,
    ),
    "wrap-instance-occurrence": Repair(
        name="wrap-instance-occurrence",
        condition="",
        summary="put a lone occurrence in the list its template declares",
        transform=wrap_instance_occurrence,
        invariant=only_wrapped_occurrences,
        needs_template=True,
        error_pattern=ARRAY_EXPECTED_ERROR,
    ),
    "unwrap-instance-occurrence": Repair(
        name="unwrap-instance-occurrence",
        condition="",
        summary="take a lone occurrence out of a list its template does not declare",
        transform=unwrap_instance_occurrence,
        invariant=only_unwrapped_occurrences,
        needs_template=True,
        error_pattern=OBJECT_EXPECTED_ERROR,
    ),
    "declare-instance-field": Repair(
        name="declare-instance-field",
        condition="",
        summary="declare a field the template's instances already carry",
        transform=declare_instance_field,
        invariant=only_declared_fields,
        needs_template=False,
    ),
    "free-controlled-field": Repair(
        name="free-controlled-field",
        condition="",
        summary="let a named field hold free text instead of a term",
        transform=free_controlled_field,
        invariant=only_freed_controlled_fields,
        needs_template=False,
    ),
    "settle-instance-term-label": Repair(
        name="settle-instance-term-label",
        condition="",
        summary="put a controlled field's value behind the term its label names",
        transform=settle_instance_term_label,
        invariant=only_settled_term_labels,
        needs_template=True,
        error_pattern=VALUE_SHAPE_ERROR,
    ),
    "settle-instance-iri-value": Repair(
        name="settle-instance-iri-value",
        condition="",
        summary="take an @value out of a field whose schema admits only an IRI",
        transform=settle_instance_iri_value,
        invariant=only_settled_iri_values,
        needs_template=True,
        error_pattern=VALUE_SHAPE_ERROR,
    ),
    "drop-keyword-value-type": Repair(
        name="drop-keyword-value-type",
        condition="value-type-keyword",
        summary='delete "@type": "@id" from link and controlled-term values, where it names no class',
        transform=drop_keyword_value_types,
        invariant=only_dropped_keyword_value_types,
    ),
    "settle-instance-empty-shape": Repair(
        name="settle-instance-empty-shape",
        condition="",
        summary="write an absent value in the form its own field takes",
        transform=settle_instance_empty_shape,
        invariant=only_settled_empty_shapes,
        needs_template=True,
        error_pattern=VALUE_SHAPE_ERROR,
    ),
    "complete-instance-context": Repair(
        name="complete-instance-context",
        condition="",
        summary="give an instance the @context entries its template requires and states",
        transform=complete_instance_context,
        invariant=only_added_context_entries,
        needs_template=True,
        error_pattern=MISSING_CHILD_ERROR,
    ),
    "restate-instance-literal": Repair(
        name="restate-instance-literal",
        condition="",
        summary="write a literal as the JSON type its field's schema states",
        transform=restate_instance_literal,
        invariant=only_restated_literals,
        needs_template=True,
        error_pattern=TYPE_EXPECTED_ERROR,
    ),
    "drop-static-field-from-instance": Repair(
        name="drop-static-field-from-instance",
        condition="",
        summary="remove a static field an instance was given",
        transform=drop_static_field_from_instance,
        invariant=only_dropped_static_fields,
        needs_template=True,
        error_pattern=MISSING_CHILD_ERROR,
    ),
    "complete-instance": Repair(
        name="complete-instance",
        condition="",
        summary="give an instance the shape its template declares, with nothing filled in",
        transform=complete_instance,
        invariant=only_completed_absences,
        needs_template=True,
        error_pattern=MISSING_CHILD_ERROR,
    ),
    "align-instance-context-iris": Repair(
        name="align-instance-context-iris",
        condition="",
        summary="rewrite an instance's @context property IRIs to the ones its template names",
        transform=align_instance_context_iris,
        invariant=only_aligned_context_iris,
        needs_template=True,
        error_pattern=CONTEXT_ENUM_ERROR,
    ),
    "drop-static-field-demands": Repair(
        name="drop-static-field-demands",
        condition="static-field-required",
        summary="stop a container demanding a static field its instances never carry",
        transform=drop_static_field_demands,
        invariant=only_dropped_static_demands,
    ),
    "drop-instance-demands-from-element": Repair(
        name="drop-instance-demands-from-element",
        condition="",
        summary="stop an element declaration demanding the members only an instance root carries",
        transform=drop_instance_demands_from_element,
        invariant=only_dropped_instance_demands,
        error_pattern=MISSING_CHILD_ERROR,
    ),
    "complete-context-required": Repair(
        name="complete-context-required",
        condition="child-context-required-missing",
        summary="list in @context.required every child the container already maps",
        transform=complete_context_required,
        invariant=only_completed_context_required,
    ),
    "complete-child-required": Repair(
        name="complete-child-required",
        condition="",
        summary="list in required every child an instance carries, as both libraries write it",
        transform=complete_child_required,
        invariant=only_completed_child_required,
    ),
    "wrap-inherently-multiple": Repair(
        name="wrap-inherently-multiple",
        condition="inherently-multiple-child-object",
        summary="deploy an inherently multiple child as the array it always serializes to",
        transform=wrap_inherently_multiple,
        invariant=only_wrapped_inherently_multiple,
    ),
    "name-controlled-term-field": Repair(
        name="name-controlled-term-field",
        condition="input-type-unknown",
        summary="write controlled-term as the textfield the model actually has",
        transform=name_a_controlled_term_field_as_it_is_modelled,
        invariant=only_named_controlled_term_fields,
    ),
    "drop-unresolvable-default": Repair(
        name="drop-unresolvable-default",
        condition="default-value-kind-mismatch",
        summary="remove a default naming a term the field offers no way to reach",
        transform=drop_unresolvable_default,
        invariant=only_dropped_unresolvable_defaults,
    ),
    "derive-absent-provenance": Repair(
        name="derive-absent-provenance",
        condition="provenance-absent",
        summary="fill a null creation date or author from what the last change records",
        transform=derive_absent_provenance,
        invariant=only_derived_absent_provenance,
    ),
    "state-temporal-precision": Repair(
        name="state-temporal-precision",
        condition="temporal-precision-absent",
        summary="say what precision a temporal field is read at, where it says nothing",
        transform=state_temporal_precision,
        invariant=only_stated_temporal_precision,
    ),
    "present-choices-as-a-list": Repair(
        name="present-choices-as-a-list",
        condition="field-offers-choices-it-cannot-present",
        summary="make a field that lists permitted values a single-select list",
        transform=present_choices_as_a_list,
        invariant=only_presented_choices_as_a_list,
    ),
    "drop-blank-literal": Repair(
        name="drop-blank-literal",
        condition="literal-label-blank",
        summary="remove a permitted value that has no label",
        transform=drop_blank_literal,
        invariant=only_dropped_blank_literals,
    ),
    "drop-unresolved-class-constraint": Repair(
        name="drop-unresolved-class-constraint",
        condition="class-constraint-unresolved",
        summary="remove a class constraint whose URI is the empty string",
        transform=drop_unresolved_class_constraint,
        invariant=only_dropped_unresolved_class_constraints,
    ),
    "default-unreadable-version": Repair(
        name="default-unreadable-version",
        condition="artifact-version-unreadable",
        summary="give a draft whose version carries no version the default a new artifact gets",
        transform=default_unreadable_version,
        invariant=only_defaulted_unreadable_version,
    ),
    "settle-prerelease-version": Repair(
        name="settle-prerelease-version",
        condition="artifact-version-prerelease",
        summary="write a draft's prerelease version as its release, discarding the tag",
        transform=settle_prerelease_version,
        invariant=only_settled_prerelease_version,
    ),
    "canonicalise-iri-field-required": Repair(
        name="canonicalise-iri-field-required",
        condition="iri-field-required",
        summary="remove legacy IRI-field presence requirements to match the Java model",
        transform=canonicalise_iri_field_required,
        invariant=only_canonicalised_iri_field_required,
    ),
    "drop-noncanonical-context-demands": Repair(
        name="drop-noncanonical-context-demands", condition="noncanonical-context-demands",
        summary="stop demanding context entries for absent children or attribute-value groups",
        transform=drop_noncanonical_context_demands,
        invariant=only_dropped_noncanonical_context_demands,
    ),
    "canonicalise-field-required": Repair(
        name="canonicalise-field-required",
        condition="required-names-undeclared-key",
        summary="give a field the `required` its declared shape calls for",
        transform=canonicalise_field_required,
        invariant=only_canonicalised_field_required,
    ),
    "complete-literal-required": Repair(
        name="complete-literal-required",
        condition="literal-required-absent",
        summary="give a literal field whose `required` is absent or empty the list both libraries write",
        transform=complete_literal_required,
        invariant=only_completed_literal_required,
    ),
    "settle-literal-value-slot": Repair(
        name="settle-literal-value-slot",
        condition="literal-field-declares-iri-slot",
        summary="drop the unused @id slot from a literal field that declares both, and state its `required`",
        transform=settle_literal_value_slot,
        invariant=only_settled_literal_value_slot,
    ),
    "settle-term-value-slot": Repair(
        name="settle-term-value-slot",
        condition="term-field-declares-value-slot",
        summary="drop the unused @value slot from named vocabulary-constrained fields that hold terms",
        transform=settle_term_value_slot,
        invariant=only_settled_term_value_slot,
    ),
    "settle-list-value-slot": Repair(
        name="settle-list-value-slot",
        condition="list-declares-iri-slot",
        summary="give a text-option list the @value slot in place of @id, and state its `required`",
        transform=settle_list_value_slot,
        invariant=only_settled_list_value_slots,
    ),
    "apply-canonical-term-fields": Repair(
        name="apply-canonical-term-fields",
        condition="vocabulary-constrained-literal-field",
        summary="write planned vocabulary-constrained text fields as the library renders controlled-term fields",
        transform=apply_canonical_term_fields,
        invariant=only_canonical_term_fields,
    ),
    "retype-as-literal-field": Repair(
        name="retype-as-literal-field",
        condition="literal-field-with-iri-slot",
        summary="make a named numeric or temporal field with an IRI slot the literal its input type says",
        transform=retype_as_literal_field,
        invariant=only_retyped_literal_fields,
    ),
    "settle-stray-iri-literal": Repair(
        name="settle-stray-iri-literal",
        condition="literal-field-holds-iri",
        summary="write a named literal field holding a bare IRI as its empty literal",
        transform=settle_stray_iri_literal,
        invariant=only_settled_stray_iri_literals,
        needs_template=True,
    ),
    "retype-as-term-field": Repair(
        name="retype-as-term-field",
        condition="term-field-with-literal-input-type",
        summary="make a named numeric or temporal field that holds terms a controlled-term field",
        transform=retype_as_term_field,
        invariant=only_retyped_term_fields,
    ),
    "settle-empty-term-literal": Repair(
        name="settle-empty-term-literal",
        condition="empty-literal-in-term-field",
        summary="write an empty literal in a named term field as {}, the form absence takes there",
        transform=settle_empty_term_literal,
        invariant=only_settled_empty_term_literals,
        needs_template=True,
    ),
    "drop-empty-instance-iri": Repair(
        name="drop-empty-instance-iri",
        condition="empty-instance-iri",
        summary="take an empty @id out of a field that holds no IRI",
        transform=drop_empty_instance_iri,
        invariant=only_dropped_empty_instance_iri,
        error_pattern=EMPTY_IRI_ERROR,
    ),
    "compose-artifact-title": Repair(
        name="compose-artifact-title",
        condition="title-not-composed",
        summary="write the title an artifact's name and kind compose, where it holds another",
        transform=compose_artifact_title,
        invariant=only_composed_artifact_title,
    ),
    "decode-constraint-iri": Repair(
        name="decode-constraint-iri",
        condition="uri-unexpected",
        summary="write a constraint's address as the IRI it is, not as an escaped copy of one",
        transform=decode_constraint_iri,
        invariant=only_decoded_constraint_iri,
    ),
    "resolve-constraint-source": Repair(
        name="resolve-constraint-source",
        condition="acronym-unexpected",
        summary="write the address a constraint's vocabulary is reached by, where one was confirmed",
        transform=resolve_constraint_source,
        invariant=only_resolved_constraint_source,
    ),
    "narrow-ontology-constraint-to-branch": Repair(
        name="narrow-ontology-constraint-to-branch",
        condition="ontology-constraint-too-broad",
        summary="constrain a field to the branch its author meant, not to the whole ontology",
        transform=narrow_ontology_constraint_to_branch,
        invariant=only_narrowed_ontology_constraint,
    ),
    "drop-unusable-previous-version": Repair(
        name="drop-unusable-previous-version",
        condition="pav:previousVersion-unexpected",
        summary="stop an artifact naming a predecessor by something that is not one",
        transform=drop_unusable_previous_version,
        invariant=only_dropped_unusable_previous_version,
    ),
    "drop-blank-unit-of-measure": Repair(
        name="drop-blank-unit-of-measure",
        condition="unitOfMeasure-unexpected",
        summary="stop a field stating a unit of measure that names no unit",
        transform=drop_blank_unit_of_measure,
        invariant=only_dropped_blank_unit_of_measure,
    ),
    "narrow-multi-select-value": Repair(
        name="narrow-multi-select-value",
        condition="multi-select-value-typed-as-array",
        summary="type one answer of a multi-select as the string it is, not as another array",
        transform=narrow_multi_select_value,
        invariant=only_narrowed_multi_select_value,
    ),
    "pad-artifact-version": Repair(
        name="pad-artifact-version",
        condition="artifact-version-unpadded",
        summary="write a short numeric pav:version as the three-part version it means",
        transform=pad_artifact_version,
        invariant=only_padded_artifact_version,
    ),
    "stamp-static-field-model-version": Repair(
        name="stamp-static-field-model-version",
        condition="model-version-absent",
        summary="declare the current model version on a static field that states none",
        transform=stamp_static_field_model_version,
        invariant=only_stamped_static_field_model_version,
    ),
    "stamp-model-version": Repair(
        name="stamp-model-version",
        condition="schema-version-stale",
        also_conditions=("schema-version-nested-stale",),
        summary="write the current model version on every definition that already conforms to it",
        transform=stamp_model_version,
        invariant=only_stamped_model_version,
    ),
    "complete-ui-order": Repair(
        name="complete-ui-order",
        condition="ui-order-missing-child",
        summary="append to _ui.order the children a container declares but does not list",
        transform=complete_ui_order,
        invariant=only_appended_ui_order,
    ),
    "drop-unusable-order-entries": Repair(
        name="drop-unusable-order-entries",
        condition="ui-order-orphan-entry",
        summary="remove the _ui.order entries that name no child and never could",
        transform=drop_unusable_order_entries,
        invariant=only_dropped_unusable_order_entries,
    ),
    "require-context": Repair(
        name="require-context",
        condition="",
        summary="put @context back at the head of a container's required array",
        transform=require_context,
        invariant=only_required_context,
        error_pattern=MISSING_CONTEXT_REQUIRED_ERROR,
    ),
    "rename-legacy-temporal-input-type": Repair(
        name="rename-legacy-temporal-input-type",
        condition="",
        summary="give a field declared date the name the model now uses for a temporal field",
        transform=rename_legacy_temporal_input_type,
        invariant=only_renamed_legacy_temporal_input_types,
        error_pattern=LITERAL_INPUT_TYPE_ERROR,
    ),
    "settle-controlled-term-field": Repair(
        name="settle-controlled-term-field",
        condition="",
        summary="declare as a controlled-term field one whose value and constraints already are",
        transform=settle_controlled_term_field,
        invariant=only_settled_controlled_term_fields,
        error_pattern=IRI_INPUT_TYPE_ERROR,
    ),
    "drop-empty-orphan-property-mapping": Repair(
        name="drop-empty-orphan-property-mapping",
        condition="decision-iri-empty",
        summary="remove a property mapping that names no child and maps it to an empty IRI",
        transform=drop_empty_orphan_property_mappings,
        invariant=only_dropped_empty_orphan_property_mappings,
    ),
    "drop-blank-orphan-property-label": Repair(
        name="drop-blank-orphan-property-label",
        condition="",
        summary="remove a blank property label left behind by a child that no longer exists",
        transform=drop_blank_orphan_property_labels,
        invariant=only_dropped_blank_orphan_property_labels,
        error_pattern=BLANK_PROPERTY_LABEL_ERROR,
    ),
    "settle-constraint-actions": Repair(
        name="settle-constraint-actions",
        condition="",
        summary="give a value-constraint action the source it names, or drop it where it names nothing",
        transform=settle_constraint_actions,
        invariant=only_settled_constraint_actions,
        error_pattern=MISSING_ACTION_SOURCE_ERROR,
    ),
    "reclassify-static-field": Repair(
        name="reclassify-static-field",
        condition="",
        summary="give a definition that is a static field in all but its @type that type",
        transform=reclassify_static_field,
        invariant=only_reclassified_static_fields,
        error_pattern=STATIC_INPUT_TYPE_ERROR,
    ),
    "drop-zero-term-count": Repair(
        name="drop-zero-term-count",
        condition="num-terms-zero",
        summary="delete a numTerms written as zero, which claims a constraint matches nothing",
        transform=drop_zero_term_count,
        invariant=only_dropped_zero_term_counts,
    ),
    "drop-stray-cardinality-keys": Repair(
        name="drop-stray-cardinality-keys",
        condition="stray-cardinality-keys",
        summary="delete minItems and maxItems from a child deployed as a single object",
        transform=drop_stray_cardinality_keys,
        invariant=only_dropped_stray_cardinality_keys,
    ),
    "settle-temporal-type": Repair(
        name="settle-temporal-type",
        condition="temporal-type-absent",
        summary="write the temporal type a field's own granularity already settles",
        transform=settle_temporal_type,
        invariant=only_settled_temporal_types,
    ),
    "derive-title": Repair(
        name="derive-title",
        condition="title-not-canonical",
        also_conditions=("title-not-canonical-nested",),
        summary="compose every definition's title from its own name, as an ordinary write does",
        transform=derive_title,
        invariant=only_derived_title,
    ),
    "mint-property-iris": Repair(
        name="mint-property-iris",
        condition="child-property-iri-unusable",
        summary="replace a child's property IRI where the stored one is not an absolute IRI",
        transform=mint_property_iris,
        invariant=only_minted_property_iris,
    ),
    "mint-child-ids": Repair(
        name="mint-child-ids",
        condition="child-id-unusable",
        summary="give every child whose own @id is missing or not an absolute IRI a fresh one",
        transform=mint_child_ids,
        invariant=only_minted_child_ids,
    ),
}


# --------------------------------------------------------------------------------------------------
# A client that may also write, under the audit's transport discipline
# --------------------------------------------------------------------------------------------------


class RepairClient(rest.GetOnlyClient):
    """The audit's client, plus the one write this tool performs.

    Inherits its TLS handling, its refusal to follow a redirect with the API key attached, and its
    origin check, so a repair cannot send credentials anywhere the audit would not.
    """

    def put_verbatim(self, path: str, body: Any, etag: Optional[str]) -> tuple[int, Optional[str]]:
        if not etag or etag.startswith("W/"):
            raise ValueError("a strong ETag from the current stored body is required")
        if not path.startswith("/"):
            raise ValueError("request path must start with /")
        url = self.server + path + "?verbatim=true"
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme, parsed.netloc) != self.origin:
            raise ValueError("refusing to send the API key outside the configured origin")
        headers = {
            "Authorization": f"apiKey {self.api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if etag:
            headers["If-Match"] = etag
        request = urllib.request.Request(
            url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=headers, method="PUT",
        )
        if self.delay:
            time.sleep(self.delay)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                return response.status, response.headers.get("ETag")
        except urllib.error.HTTPError as error:
            detail = error.read(600).decode("utf-8", errors="replace")
            raise rest.ResponseError(f"PUT {path} returned {error.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError) as error:
            raise rest.ResponseError(f"PUT {path} failed: {type(error).__name__}: {error}") from None

    def get_with_etag(self, path: str) -> tuple[Any, Optional[str]]:
        """The audit's GET returns only the body; a conditional write needs the revision with it."""
        url = self.server + path
        request = urllib.request.Request(
            url, headers={"Authorization": f"apiKey {self.api_key}", "Accept": "application/json"},
            method="GET",
        )
        if self.delay:
            time.sleep(self.delay)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                return json.load(response), response.headers.get("ETag")
        except urllib.error.HTTPError as error:
            if error.code == 401:
                raise rest.AuthenticationError("401 Unauthorized; check CEDAR_API_KEY") from None
            detail = error.read(300).decode("utf-8", errors="replace")
            raise rest.ResponseError(f"GET {path} returned {error.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            raise rest.ResponseError(f"GET {path} failed: {type(error).__name__}: {error}") from None


# --------------------------------------------------------------------------------------------------
# Targets, pre-images and progress
# --------------------------------------------------------------------------------------------------


def conditions_named_by(path: Path, sample: int = 5000) -> list[str]:
    """The conditions a records file measures, from its opening lines.

    Only the error path asks, so the cost is paid where the run is ending anyway, and a sample is
    enough to say which rules the file knows about.
    """
    found: set[str] = set()
    try:
        with path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream):
                if number >= sample:
                    break
                try:
                    found.update(normalized_target_record(json.loads(line)).get("conditionRules") or {})
                except (ValueError, AttributeError):
                    continue
    except OSError:
        return []
    return sorted(found)


def normalized_target_record(record: Any) -> dict:
    """One target row, whichever inventory wrote it.

    ``cedar_artifact_validation_audit.py`` writes a record per artifact carrying every condition it
    met; ``cedar_artifact_rest_audit.py`` writes a finding per defect naming one rule. Both are
    inventories a repair draws targets from, so a finding is read as the single-condition record it
    already is rather than needing a conversion step between the two tools.
    """
    if not isinstance(record, dict) or "conditionRules" in record or "artifactId" in record:
        return record if isinstance(record, dict) else {}
    if not {"rule", "artifact_id", "artifact_type"} <= set(record):
        return record
    return {
        "artifactType": record["artifact_type"],
        "artifactId": record["artifact_id"],
        "artifactName": record.get("artifact_name", ""),
        "conditionRules": {record["rule"]: 1},
    }


def targets_from_records(path: Path, conditions: list[str], patterns: list[str],
                         parser: argparse.ArgumentParser) -> list[rest.ArtifactRef]:
    """Every artifact the audit found carrying one of these conditions, or failing in one of these ways.

    Most defects are inventory conditions the audit names. Some are only a verdict: the validator
    rejects the artifact and no condition describes why, so the repair says which complaint is its own.
    """
    refs: list[rest.ArtifactRef] = []
    seen: set[tuple[str, str]] = set()
    wanted = {condition for condition in conditions if condition}
    expressions = [re.compile(pattern) for pattern in patterns]
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if wanted and not any(condition in line for condition in wanted) and not expressions:
                    continue
                record = normalized_target_record(json.loads(line))
                matched = bool(wanted & set(record.get("conditionRules") or {}))
                if not matched and expressions:
                    errors = ((record.get("validation") or {}).get("errors") or [])
                    matched = any(expression.match(str(error.get("message", "")))
                                  for error in errors for expression in expressions)
                if not matched:
                    continue
                key = (record["artifactType"], record["artifactId"])
                if key in seen:
                    continue
                seen.add(key)
                refs.append(rest.ArtifactRef(record["artifactType"], record["artifactId"],
                                             record.get("artifactName", "")))
    except (OSError, ValueError) as error:
        parser.error(f"cannot read --from-records {path}: {error}")
    if not refs:
        # A records file written before a rule existed names nothing it measures, which looks exactly
        # like a clean deployment. Say so, since the two are worth telling apart.
        seen = conditions_named_by(path)
        parser.error(
            f"no artifact in {path} carries any of {sorted(wanted)}"
            + (f" or fails in the way {arguments_repair_names(patterns)} repairs" if patterns else "")
            + (f"; that file measures {seen}, so it may predate the rule this repair selects on, in "
               "which case a fresh audit run is what is missing rather than the defect"
               if seen else "; that file records no conditions at all"))
    return refs


def arguments_repair_names(patterns: list[str]) -> str:
    return ", ".join(name for name, repair in sorted(REPAIRS.items()) if repair.error_pattern in patterns)


def preimage_path(folder: Path, ref: rest.ArtifactRef) -> Path:
    """One file per artifact, named by type and the last path segment of its IRI."""
    tail = ref.artifact_id.rstrip("/").rsplit("/", 1)[-1]
    safe = "".join(character if character.isalnum() or character in "-_." else "_" for character in tail)
    return folder / ref.artifact_type / f"{safe or 'artifact'}.json"


def save_preimage(folder: Path, ref: rest.ArtifactRef, artifact: Any, etag: Optional[str]) -> Path:
    path = preimage_path(folder, ref)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {"artifactType": ref.artifact_type, "artifactId": ref.artifact_id,
                "etag": etag, "capturedAt": audit.utc_now(), "artifact": artifact}
    # Never overwrite the recovery body from a previous attempt, including a timed-out PUT.
    if path.exists():
        path = path.with_name(f"{path.stem}-{uuid.uuid4()}.json")
    with path.open("x", encoding="utf-8") as stream:
        json.dump(document, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    return path


@dataclass
class Progress:
    total: int
    started: float = field(default_factory=time.monotonic)
    last_report: float = field(default_factory=time.monotonic)
    done: int = 0
    outcomes: collections.Counter = field(default_factory=collections.Counter)
    paths_removed: int = 0

    def note(self, outcome: str, removed: int = 0) -> None:
        self.done += 1
        self.outcomes[outcome] += 1
        if outcome in {"repaired", "would-repair"}:
            self.paths_removed += removed

    def due(self, every: int, seconds: float) -> bool:
        return self.done % every == 0 or time.monotonic() - self.last_report >= seconds

    def report(self, final: bool = False, applied: bool = True) -> None:
        self.last_report = time.monotonic()
        elapsed = time.monotonic() - self.started
        timing = f"elapsed={rest.format_duration(elapsed)}"
        if not final and self.done and self.done < self.total:
            timing += f", eta={rest.format_duration((self.total - self.done) * elapsed / self.done)}"
        counts = " ".join(f"{name}={self.outcomes[name]}" for name in OUTCOMES if self.outcomes[name])
        print(f"[{'final' if final else 'progress'} {self.done}/{self.total} "
              f"{rest.completion_percent(self.done, self.total):.1f}%] {counts or 'none'}; "
              f"paths {'cleared' if applied else 'to clear'}={self.paths_removed}; {timing}", flush=True)


# --------------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------------


def validate(bridge: audit.ValidationBridge, resolver: audit.TemplateResolver,
             ref: rest.ArtifactRef, artifact: Any) -> tuple[bool, str]:
    """The library's verdict on the repaired body, as (valid, explanation)."""
    template_id = None
    if ref.artifact_type == "instance":
        template_id = artifact.get("schema:isBasedOn") if isinstance(artifact, dict) else None
        if not rest.is_absolute_iri(template_id):
            return False, "instance names no absolute template IRI"
    answer = bridge.validate(ref.artifact_type, artifact, template_id)
    if answer.get("status") == "template-missing":
        if not resolver.ensure_cached_in_bridge(template_id):
            return False, f"template {template_id} could not be read"
        answer = bridge.validate(ref.artifact_type, artifact, template_id)
    status = answer.get("status")
    if status == "valid":
        return True, ""
    if status == "invalid":
        messages = "; ".join(error.get("message", "") for error in (answer.get("errors") or [])[:3])
        return False, f"{len(answer.get('errors') or [])} error(s): {messages}"
    return False, f"{answer.get('exception') or 'bridge'}: {answer.get('message') or status}"


def bound_rules(artifact: Any) -> dict[str, Any]:
    """Project only pinned rules. Requiredness, defaults and presentation belong to the field."""
    result = {}
    for node in audit.iter_schema_nodes(artifact):
        if "_valueConstraintRef" not in node.definition:
            continue
        rules = node.definition.get("_valueConstraints")
        if isinstance(rules, dict):
            rules = {key: value for key, value in rules.items()
                     if key not in ("requiredValue", "recommendedValue", "multipleChoice", "defaultValue")}
        result[node.path] = [node.definition["_valueConstraintRef"], rules]
    return result


def apply_repairs(repairs: list[Repair], stored: Any,
                  template: Any = None) -> tuple[Any, list[dict[str, Any]]]:
    """Run each repair over the output of the one before, verifying every stage as it goes.

    An artifact carrying two defects cannot be fixed by either repair alone: the first leaves the
    artifact invalid, and the second cannot be written while the first defect still blocks it. Applied
    together they make one write that is still provably narrow, because each stage answers to its own
    invariant against its own input.
    """
    current = stored
    changes: list[dict[str, Any]] = []
    bindings = copy.deepcopy(bound_rules(stored))
    for repair in repairs:
        if repair.needs_template:
            result, staged = repair.transform(current, template)
            difference = repair.invariant(current, result, template)
        else:
            result, staged = repair.transform(current)
            difference = repair.invariant(current, result)
        if difference is not None:
            raise InvariantFailed(f"{repair.name} made an unexpected difference at {difference}")
        if not json_equal(bindings, bound_rules(result)):
            raise TransformRefused(f"{repair.name} would change a binding or its pinned rules")
        for change in staged:
            changes.append({**change, "repair": repair.name})
        current = result
    return current, changes


class InvariantFailed(Exception):
    """A transform changed something it does not speak for."""


class ReadbackFailed(RuntimeError):
    """A completed write did not preserve its contract; stop scheduling more writes."""


def modification_provenance_difference(document: Any, details: Any) -> Optional[str]:
    """Check the graph metadata the browser shows, including its numeric sorting timestamp."""
    if not isinstance(details, dict):
        return "details response is not an object"
    if document.get("oslc:modifiedBy") != details.get("oslc:modifiedBy"):
        return "oslc:modifiedBy"
    expected = document.get("pav:lastUpdatedOn")
    actual = details.get("pav:lastUpdatedOn")
    if expected is None:
        return None if actual is None and details.get("lastUpdatedOnTS") in (None, 0) else "pav:lastUpdatedOn"
    try:
        expected_date = datetime.fromisoformat(expected.replace("Z", "+00:00"))
        actual_date = datetime.fromisoformat(actual.replace("Z", "+00:00"))
        if expected_date.tzinfo is None or actual_date.tzinfo is None:
            return "pav:lastUpdatedOn (missing timezone)"
        epoch = int(expected_date.timestamp())
        if epoch != int(actual_date.timestamp()):
            return "pav:lastUpdatedOn"
        if details.get("lastUpdatedOnTS") != epoch:
            return "lastUpdatedOnTS"
    except (AttributeError, TypeError, ValueError):
        return "pav:lastUpdatedOn (unparseable timestamp)"
    return None


def repair_one(arguments: argparse.Namespace, repairs: list[Repair], client: RepairClient,
               bridge: audit.ValidationBridge, resolver: audit.TemplateResolver,
               ref: rest.ArtifactRef) -> dict[str, Any]:
    record: dict[str, Any] = {"artifactType": ref.artifact_type, "artifactId": ref.artifact_id,
                              "artifactName": ref.name,
                              "repair": ",".join(r.name for r in repairs), "at": audit.utc_now()}
    if ref.artifact_type == "value-constraint":
        raise ValueError("Standalone value constraints are inventory-only")
    path = rest.typed_artifact_path(ref)
    template: Any = None
    try:
        stored, etag = client.get_with_etag(path)
    except rest.AuthenticationError:
        raise
    except Exception as error:  # noqa: BLE001 - one unreadable artifact must not end the run
        record.update(outcome="fetch-failed", detail=str(error))
        return record
    record["etag"] = etag

    if any(repair.needs_template for repair in repairs):
        based_on = stored.get("schema:isBasedOn") if isinstance(stored, dict) else None
        if not rest.is_absolute_iri(based_on):
            record.update(outcome="transform-refused", detail="artifact names no absolute template IRI")
            return record
        record["templateId"] = based_on
        template = resolver.fetch_body(based_on)
        if template is None:
            record.update(outcome="transform-refused",
                          detail=f"template could not be read: "
                                 f"{resolver.unresolved.get(based_on, {}).get('error', '')}")
            return record

    try:
        repaired, changes = apply_repairs(repairs, stored, template)
    except TransformRefused as refusal:
        record.update(outcome="transform-refused", detail=str(refusal))
        return record
    except InvariantFailed as failure:
        record.update(outcome="invariant-failed", detail=str(failure))
        return record
    record["changes"] = changes
    record["pathsRemoved"] = [change["path"] for change in changes]
    if not changes:
        valid, explanation = validate(bridge, resolver, ref, stored)
        record.update(outcome="already-clean" if valid else "still-invalid")
        if not valid:
            record["detail"] = explanation
        return record

    valid, explanation = validate(bridge, resolver, ref, repaired)
    if not valid:
        record.update(outcome="still-invalid", detail=explanation)
        return record

    # Since release 2.9.25 the server stores a fractional JSON number as Mongo Decimal128 and serves it
    # back as {"$numberDecimal": ...}, which the validator refuses, so a write would damage the artifact.
    # cedar-microservice-libraries fe3fd3ce renders it as the number again; until production carries
    # that fix, such an artifact is held unwritten.
    fraction = next(fractional_numbers(repaired), None)
    if fraction is not None and not arguments.allow_fractional_numbers:
        record.update(outcome="fractional-number-held",
                      detail=f"holds the fractional number {fraction[1]!r} at {fraction[0]}, which the "
                             "server would store and serve back as $numberDecimal")
        return record

    # A verbatim write sets the graph's modification provenance from the document it writes. Where
    # that document and the graph disagree, such as a legacy user IRI in the document and the current
    # one in the graph, the write would replace what the graph holds, so the artifact is held rather
    # than written. The comparison is with the candidate, not the stored body, because the candidate is
    # what the graph receives: a repair that restates the modifier the graph already holds agrees.
    try:
        details = client.get_json(path + "/details")
    except rest.AuthenticationError:
        raise
    except Exception as error:  # noqa: BLE001
        record.update(outcome="fetch-failed", detail=f"details could not be read: {error}")
        return record
    record["graphProvenanceBefore"] = {key: details.get(key) for key in
        ("oslc:modifiedBy", "pav:lastUpdatedOn", "lastUpdatedOnTS")} if isinstance(details, dict) else None
    graph_difference = modification_provenance_difference(repaired, details)
    if graph_difference is not None:
        if not arguments.replace_graph_provenance:
            record.update(outcome="graph-provenance-held",
                          detail=f"the graph's {graph_difference} differs from the document's, and a "
                                 "verbatim write would replace it")
            return record
        # The values replaced stay in the record, so a later restoration can find them.
        record["graphProvenanceReplaced"] = graph_difference

    if not arguments.apply:
        record.update(outcome="would-repair")
        return record

    record["preimage"] = str(save_preimage(Path(arguments.preimages), ref, stored, etag))
    try:
        status, new_etag = client.put_verbatim(path, repaired, etag)
    except Exception as error:  # noqa: BLE001 - a refused write is reported, not fatal
        record.update(outcome="write-failed", detail=str(error))
        return record
    record.update(outcome="repaired", status=status, newEtag=new_etag)

    if arguments.verify:
        try:
            back, _ = client.get_with_etag(path)
            difference = next(differences(repaired, back), None)
            valid_back, explanation = validate(bridge, resolver, ref, back)
            record["verified"] = difference is None and valid_back
            if difference is not None:
                record["detail"] = f"stored body differs from the submitted candidate at {difference[0]}"
            elif not valid_back:
                record["detail"] = f"stored body does not validate: {explanation}"
            else:
                details = client.get_json(path + "/details")
                record["graphProvenance"] = {key: details.get(key) for key in
                    ("oslc:modifiedBy", "pav:lastUpdatedOn", "lastUpdatedOnTS")}
                graph_difference = modification_provenance_difference(repaired, details)
                if graph_difference is not None:
                    record["verified"] = False
                    record["detail"] = "graph modification provenance differs at " + graph_difference
        except Exception as error:  # noqa: BLE001
            record["verified"] = False
            record["detail"] = f"read-back failed: {error}"
    return record


def already_done(path: Path, chain: str, parser: argparse.ArgumentParser
                 ) -> dict[tuple[str, str], dict[str, Any]]:
    """The record of every artifact an earlier run of this repair finished, by artifact.

    Finished means repaired or found already clean, by the same chain of repairs: an artifact
    another repair finished in the same file is not finished for this one. Every other outcome is
    tried again. A record without a ``repair`` field predates the field and is taken at its word.
    """
    done: dict[tuple[str, str], dict[str, Any]] = {}
    dropped = rest.trim_torn_tail(path)
    if dropped:
        print(f"Dropped the last {dropped} bytes of {path}: a record the stopped run cut short")
    if not path.exists():
        return done
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                record = json.loads(line)
                if record.get("repair", chain) != chain:
                    continue
                if record.get("outcome") in {"repaired", "already-clean"}:
                    done[(record["artifactType"], record["artifactId"])] = record
    except (OSError, ValueError) as error:
        parser.error(f"cannot read --out for --resume: {error}")
    return done


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Repair one narrowly defined defect across stored CEDAR artifacts, verbatim.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Dry run by default. --apply writes, saving every artifact's stored body first.",
    )
    parser.add_argument("--repair", default="empty-derived-from",
                        help="repair to perform, or several comma separated to apply in one write; "
                             f"choose from {', '.join(sorted(REPAIRS))} (default: empty-derived-from)")
    parser.add_argument("--mapping",
                        help="JSON of confirmed renames, {templateId: {oldKey: newKey}}, which "
                             "rename-instance-keys applies; nothing is renamed without it")
    parser.add_argument("--repeat-children",
                        help="JSON of template children an owner has decided should repeat, "
                             "{templateId: {childName: minItems}}, which repeat-template-child applies")
    parser.add_argument("--joined-link-choices",
                        help="JSON of reviewed choices keyed by instance IRI then by link-field pointer, each "
                             "naming the joined address to keep as stored, which choose-reviewed-joined-link applies")
    parser.add_argument("--instance-mapping-plan",
                        help="JSON of reviewed instance restructurings keyed by instance IRI, each "
                             "{template, moves: [{from, to, write?}], drop: [pointer], elements: [{from, to}]}, "
                             "which apply-reviewed-instance-mapping applies")
    parser.add_argument("--required-removals",
                        help="Java-reviewed parent required-list removals keyed by artifact IRI, "
                             "with beforeSha256, afterSha256 and changes (path, before, after)")
    parser.add_argument("--schema-shape-plan",
                        help="Java-reviewed nullable @id/UI-order changes keyed by artifact IRI, "
                             "with beforeSha256, afterSha256 and changes (path, before, after)")
    parser.add_argument("--schema-context-removal-plan", help="Java-reviewed schema-context removal plan with pinned fingerprints")
    parser.add_argument("--rejected-term-defaults",
                        help="JSON mapping {artifactId: [pointerToDefaultValue]} of server-rejected controlled-term "
                             "defaultValue entries for drop-rejected-term-defaults")
    parser.add_argument("--standard-context-plan",
                        help="fingerprint-pinned standard context additions and dependent-instance checks")
    parser.add_argument("--context-object-plan",
                        help="Java-reviewed context object additions with pinned before/after hashes "
                             "and complete, conflict-free dependent-instance check results")
    parser.add_argument("--declare-fields",
                        help="JSON: template IRI -> the field declarations to add, for "
                             "declare-instance-field; nothing is declared without it")
    parser.add_argument("--canonical-term-fields",
                        help="JSON plan of fields to write as canonical controlled-term fields, "
                             "{artifactId: {beforeSha256, afterSha256, fields: {pointer: rendering}}}")
    parser.add_argument("--literal-input-fields",
                        help="JSON of numeric or temporal fields to make literal, {artifactId: [childName, "
                             "or \"\" for a standalone field]}, for retype-as-literal-field and "
                             "settle-stray-iri-literal")
    parser.add_argument("--term-input-fields",
                        help="JSON of numeric or temporal fields that hold terms, {artifactId: [childName, "
                             "or \"\" for a standalone field]}, which retype-as-term-field retypes")
    parser.add_argument("--term-fields",
                        help="JSON of fields that hold terms, {templateId: [fieldName]}, whose unused "
                             "@value slot settle-term-value-slot drops; nothing is settled without it")
    parser.add_argument("--free-fields",
                        help="JSON of fields to make free text, {templateId: [fieldName]}, which "
                             "free-controlled-field applies; nothing is freed without it")
    parser.add_argument("--acronyms",
                        help="JSON of confirmed vocabulary addresses, "
                             "{storedValue: {acronym, name, uri}}, from acronym_sheet.py, which "
                             "resolve-constraint-source applies; nothing is rewritten without it")
    parser.add_argument("--branches",
                        help="JSON of confirmed narrowings, {artifactId: {entryPath: branchEntry}}, "
                             "which narrow-ontology-constraint-to-branch applies; nothing is "
                             "narrowed without it")
    parser.add_argument("--placeholder-templates",
                        help="JSON list of the templates whose instances an import filled with the "
                             "DataCite locations it read from, which empty-import-placeholders empties; "
                             "nothing is emptied without it")
    parser.add_argument("--modifier-forms",
                        help="JSON of the modifier each artifact's graph holds, {artifactId: userIri}, which "
                             "restate-modifier-in-current-form writes where the document states the same "
                             "user in the legacy repo.metadatacenter.net form")
    parser.add_argument("--creators",
                        help="JSON of the creator each artifact's graph records, {artifactId: userIri}, which "
                             "state-creator-from-graph writes where the document names none")
    parser.add_argument("--created-dates",
                        help="JSON of the creation date each artifact's graph records, {artifactId: date}, which "
                             "state-created-date-from-graph writes where it is exactly one second later")
    parser.add_argument("--modified-dates",
                        help="JSON of the modification date each artifact's graph records, {artifactId: date}, "
                             "which state-dates-from-graph writes where it is exactly one second later")
    parser.add_argument("--graph-provenance",
                        help="JSON of the provenance each artifact's graph records, {artifactId: {key: value}} "
                             "for the four provenance keys, which state-provenance-from-graph writes")
    parser.add_argument("--date-orders",
                        help="JSON of the order each template's numeric dates are written in, "
                             "{templateId: \"day-first\" | \"month-first\"}, which write-date-as-iso "
                             "uses for a date whose parts cannot settle it; such dates are left without it")
    parser.add_argument("--terms",
                        help="JSON of resolved terms, {templateId: {fieldRoute: {label: term}}}, which "
                             "settle-instance-term-label applies; a term of null empties the field")
    parser.add_argument("--condition",
                        help="audit condition naming the targets (default: any condition the repairs name)")
    parser.add_argument("--from-records", required=True,
                        help="records JSONL from cedar_artifact_validation_audit.py, the target list")
    parser.add_argument("--server", default=rest.DEFAULT_SERVER,
                        help=f"resource server origin (default: {rest.DEFAULT_SERVER})")
    parser.add_argument("--api-key-file", help="read the API key from this one-line file")
    parser.add_argument("--apply", action="store_true", help="write; otherwise report what would change")
    parser.add_argument("--allow-context-migration", action="store_true",
                        help="approve property-IRI migration for the explicit --only-ids scope")
    parser.add_argument("--allow-value-deletion", action="store_true",
                        help="approve the repairs that delete what was entered (drop-undeclared-keys, "
                             "drop-term-field-text, drop-unlisted-term-class, drop-stamped-class-list, "
                             "drop-text-beside-term), for the explicit --only-ids scope")
    parser.add_argument("--allow-assumed-time", action="store_true",
                        help="approve write-date-at-midnight assuming a time the owner did not enter, for the "
                             "explicit --only-ids scope")
    parser.add_argument("--replace-graph-provenance", action="store_true",
                        help="write the explicit --only-ids scope even where the graph's modification "
                             "provenance differs from the document's, which the write replaces")
    parser.add_argument("--allow-fractional-numbers", action="store_true",
                        help="write artifacts holding a fractional number; only once the deployment "
                             "carries cedar-microservice-libraries fe3fd3ce, which serves Decimal128 "
                             "back as a number")
    parser.add_argument("--limit", type=int, help="stop after this many artifacts")
    parser.add_argument("--types", help="restrict to these artifact types, comma separated")
    parser.add_argument("--exclude-ids",
                        help="JSON list of artifact IDs to leave alone, for artifacts whose instances "
                             "rely on a value a repair would change")
    parser.add_argument("--only-ids",
                        help="JSON list of artifact IDs to restrict the run to, for trialling a repair "
                             "on artifacts chosen deliberately rather than on whichever come first")
    parser.add_argument("--out", default="cedar-artifact-repair.jsonl",
                        help="one record per artifact (default: cedar-artifact-repair.jsonl)")
    parser.add_argument("--summary", help="summary JSON path (default: <out without suffix>-summary.json)")
    parser.add_argument("--preimages", help="directory for stored bodies (default: <out without suffix>-preimages)")
    parser.add_argument("--java-log", help="the JVM's stderr (default: <out without suffix>-java.log)")
    parser.add_argument("--resume", action="store_true", help="skip artifacts already repaired or clean in --out")
    parser.add_argument("--no-verify", dest="verify", action="store_false",
                        help="do not read each artifact back after writing it")
    parser.add_argument("--progress-every", type=int, default=DEFAULT_PROGRESS_EVERY,
                        help=f"report every N artifacts (default: {DEFAULT_PROGRESS_EVERY})")
    parser.add_argument("--progress-seconds", type=float, default=DEFAULT_PROGRESS_SECONDS,
                        help=f"also report every N seconds (default: {DEFAULT_PROGRESS_SECONDS})")
    parser.add_argument("--bridge-max-restarts", type=int, default=audit.DEFAULT_BRIDGE_MAX_RESTARTS,
                        help="JVM restarts tolerated before the run stops "
                             f"(default: {audit.DEFAULT_BRIDGE_MAX_RESTARTS})")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help="artifacts repaired in parallel. Each costs three round trips and almost "
                             "no local work, so the run is latency-bound and this is what makes it "
                             f"quick (default: {DEFAULT_WORKERS}; 1 restores the serial order)")
    parser.add_argument("--delay-ms", type=int, default=0, help="polite delay before every request")
    parser.add_argument("--timeout", type=float, default=90, help="per-request timeout (default: 90)")
    parser.add_argument("--retries", type=int, default=5, help="attempts for transient GET failures")
    parser.add_argument("--java", help="java binary (default: what cedar_validate.sh java resolves)")
    parser.add_argument("--classpath", help="validation classpath (default: cedar_validate.sh classpath)")
    parser.add_argument("--jvm-heap", default="2g", help="JVM maximum heap (default: 2g)")
    parser.add_argument("--ca-file", help="additional CA bundle")
    parser.add_argument("--allow-http", action="store_true", help="allow plain HTTP, for a local test server")
    return parser


def run_repairs_parallel(pending, workers, perform, record_outcome):
    """Keep at most one artifact per worker in flight; persist each outcome exactly once."""
    refs = iter(pending)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        def fill():
            while len(futures) < workers:
                ref = next(refs, None)
                if ref is None: break
                futures[pool.submit(perform, ref)] = ref
        recorded: set[Future] = set()
        try:
            fill()
            while futures:
                completed, _ = wait(futures, return_when=FIRST_COMPLETED)
                for future in completed:
                    record = future.result()
                    # record_outcome may raise *after* durably writing an unverified result.
                    recorded.add(future)
                    record_outcome(futures[future], record)
                for future in completed:
                    del futures[future]
                    recorded.discard(future)
                fill()
        except BaseException:
            for future in futures: future.cancel()
            # Running writes finish and retain their preimage/outcome before stopping. Nothing
            # else is submitted, and an outcome that triggered the stop is not recorded twice.
            for future, ref in futures.items():
                if future in recorded or future.cancelled(): continue
                try:
                    record_outcome(ref, future.result())
                except BaseException:  # noqa: BLE001 - preserve the original interruption below
                    continue
            raise


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    names = [name.strip() for name in arguments.repair.split(",") if name.strip()]
    unknown = [name for name in names if name not in REPAIRS]
    if unknown or not names:
        parser.error(f"unknown repair {unknown or ['(none given)']}; choose from {sorted(REPAIRS)}")
    if len(set(names)) != len(names):
        parser.error("each repair may appear only once in a chain")
    repairs = [REPAIRS[name] for name in names]
    if "drop-reviewed-required-entries" in names and not arguments.required_removals:
        parser.error("drop-reviewed-required-entries requires --required-removals")
    if "apply-reviewed-schema-shapes" in names and not arguments.schema_shape_plan:
        parser.error("apply-reviewed-schema-shapes requires --schema-shape-plan")
    if "remove-reviewed-extra-schema-context" in names and not arguments.schema_context_removal_plan:
        parser.error("remove-reviewed-extra-schema-context requires --schema-context-removal-plan")
    if "drop-rejected-term-defaults" in names and not arguments.rejected_term_defaults:
        parser.error("drop-rejected-term-defaults requires --rejected-term-defaults")
    if "complete-reviewed-standard-context" in names and not arguments.standard_context_plan:
        parser.error("complete-reviewed-standard-context requires --standard-context-plan")
    if "complete-reviewed-context-object-types" in names and not arguments.context_object_plan:
        parser.error("complete-reviewed-context-object-types requires --context-object-plan")
    if "apply-reviewed-instance-mapping" in names and not arguments.instance_mapping_plan:
        parser.error("apply-reviewed-instance-mapping requires --instance-mapping-plan")
    if "choose-reviewed-joined-link" in names and not arguments.joined_link_choices:
        parser.error("choose-reviewed-joined-link requires --joined-link-choices")
    if arguments.apply and not arguments.verify:
        parser.error("production writes require read-back verification; --no-verify is dry-run only")
    if arguments.apply and ({"align-instance-context-iris", "restore-null-standard-context"} & set(names)) \
            and not (arguments.allow_context_migration and arguments.only_ids):
        parser.error("context alignment changes meaning; applying it requires "
                     "--allow-context-migration and an explicit --only-ids scope")
    if arguments.apply and "write-date-at-midnight" in names \
            and not (arguments.allow_assumed_time and arguments.only_ids):
        parser.error("write-date-at-midnight assumes a time nobody entered; applying it requires "
                     "--allow-assumed-time and an explicit --only-ids scope")
    deleting = sorted(set(names) & VALUE_DELETING_REPAIRS)
    if arguments.apply and deleting and not (arguments.allow_value_deletion and arguments.only_ids):
        parser.error(f"{', '.join(deleting)} deletes entered values; applying it requires "
                     "--allow-value-deletion and an explicit --only-ids scope")
    if arguments.replace_graph_provenance and not arguments.only_ids:
        parser.error("--replace-graph-provenance replaces what the graph records, so it needs an explicit "
                     "--only-ids scope")
    conditions = [arguments.condition] if arguments.condition \
        else [c for r in repairs for c in r.conditions]
    patterns = [] if arguments.condition else [r.error_pattern for r in repairs if r.error_pattern]
    if arguments.limit is not None and arguments.limit <= 0:
        parser.error("--limit must be positive")
    if arguments.workers <= 0:
        parser.error("--workers must be positive")
    if arguments.bridge_max_restarts <= 0:
        parser.error("--bridge-max-restarts must be positive")
    api_key = rest.resolve_api_key(arguments, parser)

    records_path = Path(arguments.out).expanduser()
    stem = records_path.stem
    summary_path = Path(arguments.summary).expanduser() if arguments.summary \
        else records_path.with_name(stem + "-summary.json")
    preimages = Path(arguments.preimages).expanduser() if arguments.preimages \
        else records_path.with_name(stem + "-preimages")
    java_log = Path(arguments.java_log).expanduser() if arguments.java_log \
        else records_path.with_name(stem + "-java.log")
    arguments.preimages = str(preimages)
    arguments.server = arguments.server.rstrip("/")
    records_path.parent.mkdir(parents=True, exist_ok=True)

    refs = targets_from_records(Path(arguments.from_records).expanduser(), conditions, patterns, parser)
    if arguments.types:
        wanted = {kind.strip() for kind in arguments.types.split(",") if kind.strip()}
        unknown = wanted - {"template", "element", "field", "instance"}
        if unknown:
            parser.error(f"unknown artifact types {sorted(unknown)}")
        refs = [ref for ref in refs if ref.artifact_type in wanted]
    if arguments.only_ids:
        try:
            wanted_ids = set(json.loads(Path(arguments.only_ids).expanduser().read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            parser.error(f"cannot read --only-ids: {error}")
        refs = [ref for ref in refs if ref.artifact_id in wanted_ids]
        if not refs:
            parser.error(f"no target is named by {arguments.only_ids}")
        print(f"Restricted to {len(refs)} artifact(s) named by {arguments.only_ids}")
    if arguments.exclude_ids:
        try:
            excluded = set(json.loads(Path(arguments.exclude_ids).expanduser().read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            parser.error(f"cannot read --exclude-ids: {error}")
        before = len(refs)
        refs = [ref for ref in refs if ref.artifact_id not in excluded]
        print(f"Excluded {before - len(refs)} artifact(s) named by {arguments.exclude_ids}")
    if any(ref.artifact_type == "value-constraint" for ref in refs):
        parser.error("standalone value constraints are inventory-only, restrict --types to repairable artifacts")
    chain = ",".join(repair.name for repair in repairs)
    done = already_done(records_path, chain, parser) if arguments.resume else {}
    finished = [done[(ref.artifact_type, ref.artifact_id)] for ref in refs
                if (ref.artifact_type, ref.artifact_id) in done]
    pending = [ref for ref in refs if (ref.artifact_type, ref.artifact_id) not in done]
    if arguments.limit is not None:
        pending = pending[:arguments.limit]
    # The summary describes the whole repair, the artifacts an earlier run finished included, so a
    # resumed run reports what one uninterrupted run would have.
    by_type = collections.Counter(record["artifactType"] for record in finished)
    by_type.update(ref.artifact_type for ref in pending)

    for repair in repairs:
        print(f"Repair: {repair.name} ({repair.summary})")
    print(f"Targets named by: {', '.join([c for c in conditions if c] + patterns) or 'nothing'}")
    print(f"Server: {arguments.server}")
    print(f"Targets: {len(pending)} artifacts "
          f"({audit.counts_text(collections.Counter(ref.artifact_type for ref in pending))}) "
          f"from {arguments.from_records}" + (f", {len(finished)} already done" if finished else ""))
    print(f"Mode: {'APPLY, writing with PUT ?verbatim=true' if arguments.apply else 'dry run, no writes'}"
          + (f"; {arguments.workers} workers" if arguments.workers > 1 else "; serial"))
    print(f"Records: {records_path}; summary: {summary_path}")
    if arguments.apply:
        print(f"Pre-images: {preimages}")
    if not pending:
        print("nothing to do")
        return 0

    for flag, supplied, into in (("--mapping", arguments.mapping, RENAMES),
                                 ("--repeat-children", arguments.repeat_children, REPEATED_CHILDREN),
                                 ("--instance-mapping-plan", arguments.instance_mapping_plan, INSTANCE_MAPPING_PLANS),
                                 ("--joined-link-choices", arguments.joined_link_choices, JOINED_LINK_CHOICES),
                                 ("--required-removals", arguments.required_removals, REQUIRED_REMOVALS),
                                 ("--schema-shape-plan", arguments.schema_shape_plan, SCHEMA_SHAPE_PLANS),
                                 ("--context-object-plan", arguments.context_object_plan, CONTEXT_OBJECT_PLANS),
                                 ("--standard-context-plan", arguments.standard_context_plan, STANDARD_CONTEXT_PLANS),
                                 ("--schema-context-removal-plan", arguments.schema_context_removal_plan, SCHEMA_CONTEXT_REMOVAL_PLANS),
                                 ("--rejected-term-defaults", arguments.rejected_term_defaults, REJECTED_TERM_DEFAULTS),
                                 ("--acronyms", arguments.acronyms, ACRONYMS),
                                 ("--branches", arguments.branches, BRANCHES),
                                 ("--terms", arguments.terms, TERMS),
                                 ("--date-orders", arguments.date_orders, DATE_ORDERS),
                                 ("--creators", arguments.creators, CREATORS),
                                 ("--created-dates", arguments.created_dates, CREATED_DATES),
                                 ("--modified-dates", arguments.modified_dates, MODIFIED_DATES),
                                 ("--graph-provenance", arguments.graph_provenance, GRAPH_PROVENANCE),
                                 ("--modifier-forms", arguments.modifier_forms, MODIFIER_FORMS),
                                 ("--placeholder-templates", arguments.placeholder_templates, PLACEHOLDER_TEMPLATES),
                                 ("--free-fields", arguments.free_fields, FREE_FIELDS),
                                 ("--term-fields", arguments.term_fields, TERM_FIELDS),
                                 ("--term-input-fields", arguments.term_input_fields, TERM_INPUT_FIELDS),
                                 ("--literal-input-fields", arguments.literal_input_fields, LITERAL_INPUT_FIELDS),
                                 ("--canonical-term-fields", arguments.canonical_term_fields, CANONICAL_TERM_FIELDS),
                                 ("--declare-fields", arguments.declare_fields, DECLARED_FIELDS)):
        if not supplied:
            continue
        try:
            into.update(json.loads(Path(supplied).expanduser().read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            parser.error(f"cannot read {flag} {supplied}: {error}")
    java, classpath = audit.resolve_toolchain(arguments, parser)
    try:
        client = RepairClient(arguments.server, api_key, timeout=arguments.timeout, retries=arguments.retries,
                              delay_ms=arguments.delay_ms, ca_file=arguments.ca_file,
                              allow_http=arguments.allow_http)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    bridge = audit.ValidationBridge(java, classpath, audit.BRIDGE_SOURCE, 200, arguments.jvm_heap,
                                    java_log, 120)
    try:
        hello = bridge.start()
    except (audit.BridgeError, TimeoutError, OSError) as error:
        parser.error(f"cannot start the validation bridge: {error} (see {java_log})")
    print(f"Validator: {hello.get('validator')} on Java {hello.get('java')}", flush=True)

    guarded_bridge = GuardedBridge(bridge, arguments.bridge_max_restarts)
    # The resolver talks to the bridge too, to hand it a template it has not cached. Through the
    # guard, or its write lands in the middle of another worker's request and each reads the
    # other's answer.
    resolver = GuardedResolver(audit.TemplateResolver(client, guarded_bridge, 200))
    progress = Progress(total=len(finished) + len(pending))
    status = "COMPLETE"
    details: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    bookkeeping = threading.Lock()
    REPORTABLE = {"still-invalid", "invariant-failed", "transform-refused", "graph-provenance-held",
                  "fractional-number-held", "fetch-failed", "write-failed"}

    def book(record: dict[str, Any]) -> None:
        progress.note(record["outcome"], len(record.get("pathsRemoved") or []))
        if record["outcome"] == "repaired" and record.get("verified") is False:
            details["unverified"].append({"artifactId": record["artifactId"],
                                          "artifactType": record["artifactType"],
                                          "detail": record.get("detail", "")})
        if record["outcome"] in REPORTABLE:
            details[record["outcome"]].append(
                {"artifactId": record["artifactId"], "artifactType": record["artifactType"],
                 "detail": record.get("detail", "")})

    for record in finished:
        book(record)
    try:
        with rest.open_private_text_file(records_path, append=arguments.resume) as stream:

            def record_outcome(ref: rest.ArtifactRef, record: dict[str, Any]) -> None:
                with bookkeeping:
                    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                    stream.flush()
                    book(record)
                    if record["outcome"] in REPORTABLE:
                        print(f"! {record['outcome']} {ref.artifact_type} {ref.artifact_id}: "
                              f"{record.get('detail', '')[:200]}", file=sys.stderr)
                    if progress.due(arguments.progress_every, arguments.progress_seconds):
                        progress.report(applied=arguments.apply)
                    if record["outcome"] == "repaired" and record.get("verified") is False:
                        raise ReadbackFailed(record.get("detail", "repair readback did not verify"))

            if arguments.workers <= 1:
                for ref in pending:
                    record_outcome(ref, repair_one(arguments, repairs, client, guarded_bridge,
                                                   resolver, ref))
            else:
                # Each artifact is independent and appears once, and every write carries If-Match, so
                # workers cannot race one another onto the same document.
                run_repairs_parallel(pending, arguments.workers,
                    lambda ref: repair_one(arguments, repairs, client, guarded_bridge, resolver, ref),
                    record_outcome)
    except KeyboardInterrupt:
        status = "INTERRUPTED"
    except rest.AuthenticationError as error:
        status = "AUTHENTICATION_ERROR"
        print(f"! {error}", file=sys.stderr)
    except ReadbackFailed as error:
        status = "READBACK_FAILED"
        print(f"! stopped further repairs: {error}", file=sys.stderr)
    except audit.BridgeError as error:
        status = "BRIDGE_FAILURE"
        print(f"! {error}", file=sys.stderr)
    finally:
        guarded_bridge.close()
        progress.report(final=True, applied=arguments.apply)

    summary = {
        "tool": {"script": Path(__file__).name, "scriptSha256": audit.file_sha256(Path(__file__)),
                 "repairs": [r.name for r in repairs], "conditions": conditions,
                 "summaries": [r.summary for r in repairs]},
        "status": status,
        "mode": "apply" if arguments.apply else "dry-run",
        "server": arguments.server,
        "finishedAt": audit.utc_now(),
        "elapsedSeconds": round(time.monotonic() - progress.started, 3),
        "targets": len(finished) + len(pending),
        "targetsByType": dict(sorted(by_type.items())),
        "outcomes": {name: progress.outcomes[name] for name in OUTCOMES if progress.outcomes[name]},
        "pathsCleared": progress.paths_removed,
        "repairedButUnverified": len(details.get("unverified", [])),
        "problems": {name: values[:200] for name, values in details.items()},
        "files": {"records": str(records_path), "preimages": str(preimages) if arguments.apply else None},
    }
    rest.atomic_write_json(summary_path, summary)

    print("\n=== Summary ===")
    print(f"status: {status}; mode: {'apply' if arguments.apply else 'dry run'}")
    for name in OUTCOMES:
        if progress.outcomes[name]:
            print(f"  {name:<16} {progress.outcomes[name]}")
    print(f"paths {'cleared' if arguments.apply else 'to clear'}: {progress.paths_removed}")
    print(f"records: {records_path}")
    print(f"summary: {summary_path}")
    if arguments.apply:
        print(f"pre-images: {preimages}")
    else:
        print("no writes were issued; re-run with --apply to repair")
    if details.get("unverified"):
        print(f"  repaired but read-back could not confirm: {len(details['unverified'])}")
    failed = sum(progress.outcomes[name] for name in ("write-failed", "invariant-failed", "fetch-failed")) \
        + len(details.get("unverified", []))
    if status != "COMPLETE":
        return 2
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
