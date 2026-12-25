#!/usr/bin/env python3
"""Replace the legacy value sets in stored templates, elements and fields, and the answers they gave.

A field that lists its answers through ``_valueConstraints.valueSets`` depends on a BioPortal value-set
collection. This tool moves each such field to rules CEDAR holds itself. A field takes the first of these
that fits:

1. ``cde``. The field is a copy of a CDE the legacy importer created, and the direct importer has published
   the same CDE. The copy becomes a copy of the new CDE. Public identifiers match them, at the same version
   or the newest published one.
2. ``bound``. The field states one value set and nothing else, and the direct importer has published that
   value domain. The field is bound to the published value constraint.
3. ``new``. The field states nothing but value sets, and no published value constraint holds the same
   answers, or its author removed some. A new value constraint holds exactly the answers offered today.
4. ``inline``. The field also states branches, ontologies or classes, or its "set" is a single term. The
   set's answers join the field's own ``classes``.

A form keeps what its author chose: the wording, whether an answer is required, whether the field is hidden,
the default. A ``move`` action is dropped, because no CEDAR service applies one. A field whose answers no
source lists is held and reported, never guessed.

A value set that states another ``sourceSystem`` than BioPortal, such as an EPA method list, is not a legacy
one. CEDAR serves it from its own terminology store under a version. A field that uses only such sets is left
as it is and counted. A field that mixes them with legacy sets is held.

An instance stores the address of the term it chose. Where the new rules give the same answer another
address, the stored address is replaced and the stored label kept. An answer the new rules do not offer is
left as it is and reported. A default the new rules do not offer is removed and reported, because the server
refuses it.

The stages are separate. ``apply`` and ``restore`` write, and only when told to:

    retire_value_sets.py catalogue --ledger ledger.json --crosswalk crosswalk.json --members members.json \\
        --legacy-fields legacy-fields.json --server https://resource... --api-key-file key --out catalogue.json
    retire_value_sets.py plan --catalogue catalogue.json --snapshot archive.tar.zst --out plan.json
    retire_value_sets.py apply --plan plan.json --catalogue catalogue.json --folder <folder IRI> \\
        --server https://resource... --api-key-file key --work run/            # reports only
    retire_value_sets.py apply ... --apply                                     # writes
    retire_value_sets.py restore --work run/ --server https://resource... --api-key-file key [--apply]

``apply`` publishes the new value constraints, then replaces each document with ``PUT ?verbatim=true`` under
its ETag. It refuses a document that changed after the plan, validates every candidate, saves the stored
body first and reads the result back. It resumes from ``--work``. ``restore`` puts the saved bodies back,
except where a document changed after its conversion. The value constraints stay published.
"""

from __future__ import annotations

import argparse
import collections
import copy
import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "artifacts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cedar_artifact_repair as repair  # noqa: E402
import cedar_artifact_rest_audit as rest  # noqa: E402
import cedar_artifact_validation_audit as audit  # noqa: E402

CORE = "https://schema.metadatacenter.org/core/"
FIELD, ELEMENT = CORE + "TemplateField", CORE + "TemplateElement"
MODEL_VERSION = "1.7.0"
SOURCES = ("ontologies", "valueSets", "classes", "branches")
# The source of an answer that its list defines, as the direct importer writes it. A kept answer takes it too,
# so that no converted field depends on a legacy collection.
LIST_SOURCE = "LOCAL"
CONSTRAINT_CONTEXT = {
    "xsd": "http://www.w3.org/2001/XMLSchema#", "pav": "http://purl.org/pav/",
    "bibo": "http://purl.org/ontology/bibo/", "oslc": "http://open-services.net/ns/core#",
    "schema": "http://schema.org/", "skos": "http://www.w3.org/2004/02/skos/core#",
    **{name: {"@type": "xsd:string"} for name in ("schema:name", "schema:description", "skos:prefLabel", "skos:altLabel")},
    **{name: {"@type": "xsd:dateTime"} for name in ("pav:createdOn", "pav:lastUpdatedOn")},
    **{name: {"@type": "@id"} for name in ("pav:createdBy", "oslc:modifiedBy")}}
# What a bound field states for itself. Everything else in its rules comes from the constraint.
FIELD_LOCAL = ("requiredValue", "recommendedValue", "multipleChoice", "defaultValue")
# What a copy of a CDE keeps from the form it is in.
AUTHORED = ("skos:prefLabel", "skos:altLabel", "schema:name", "schema:description", "title", "description",
            "_ui", "_annotations")
# What a field that is its own artifact, derived from a CDE, keeps as well.
IDENTITY = ("@id", "bibo:status", "pav:version", "pav:previousVersion", "pav:createdOn", "pav:createdBy",
            "pav:lastUpdatedOn", "oslc:modifiedBy")
DOMAIN = re.compile(r"/VD(\d+)v([\d.]+)$")


class Held(Exception):
    """A field that cannot be converted without guessing."""


def digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def tail(iri: Any) -> str:
    return str(iri or "").rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1]


def text(value: Any) -> str:
    return str(value or "").strip().lower()


def version_order(version: Any) -> tuple[int, ...]:
    numbers = [int(part) for part in re.findall(r"\d+", str(version))][:3]
    return tuple(numbers + [0] * (3 - len(numbers)))


def newest(versions: dict[str, Any], wanted: Any) -> Optional[str]:
    """The published version equal to ``wanted``, or the newest one after it."""
    exact = [key for key in versions if version_order(key) == version_order(wanted)]
    if exact:
        return exact[0]
    later = [key for key in versions if version_order(key) > version_order(wanted)]
    return max(later, key=version_order) if later else None


# --------------------------------------------------------------------------------------------------
# Reading a stored schema
# --------------------------------------------------------------------------------------------------


def fields(node: Any, pointer: str = "", route: tuple[str, ...] = ()
           ) -> Iterator[tuple[str, tuple[str, ...], dict[str, Any]]]:
    """Every field of a schema artifact, as its JSON pointer, its route by name and the definition."""
    if not isinstance(node, dict):
        return
    if node.get("@type") == FIELD:
        yield pointer, route, node
        return
    for name, child in (node.get("properties") or {}).items():
        if not isinstance(child, dict):
            continue
        here = f"{pointer}/properties/{rest.json_pointer_component(name)}"
        if child.get("type") == "array" and isinstance(child.get("items"), dict):
            child, here = child["items"], here + "/items"
        if child.get("@type") in (FIELD, ELEMENT):
            yield from fields(child, here, route + (name,))


def constraints(field: dict[str, Any]) -> dict[str, Any]:
    value = field.get("_valueConstraints")
    return value if isinstance(value, dict) else {}


def from_an_authority(value_set: Any) -> bool:
    """Whether CEDAR serves the set from its own store for an authority other than BioPortal."""
    return isinstance(value_set, dict) and text(value_set.get("sourceSystem")) not in ("", "bioportal")


def legacy_cde(field: dict[str, Any], catalogue: dict[str, Any]) -> Optional[str]:
    """The legacy importer's field this one is, or is derived from."""
    return next((iri for iri in (field.get("@id"), field.get("pav:derivedFrom"))
                 if iri in catalogue["legacyFields"]), None)


# --------------------------------------------------------------------------------------------------
# Deciding what a field becomes
# --------------------------------------------------------------------------------------------------


def listed_answers(value_set: dict[str, Any], catalogue: dict[str, Any]) -> list[dict[str, str]]:
    """What the legacy collection lists for a set."""
    return (catalogue["sets"].get(tail(value_set.get("uri"))) or {}).get("values") or []


def published_domain(value_set: dict[str, Any], catalogue: dict[str, Any]
                     ) -> tuple[Optional[str], list[dict[str, str]]]:
    """The published value domain a set corresponds to, if any, with its answers."""
    match = DOMAIN.search(str(value_set.get("uri") or ""))
    published = catalogue["domains"].get(match.group(1)) or {} if match else {}
    version = newest(published, match.group(2)) if match else None
    return (f"{match.group(1)}v{version}", published[version]["values"]) if version is not None else (None, [])


def current_answers(sets: list[dict[str, Any]], published: list[dict[str, str]],
                    catalogue: dict[str, Any]) -> list[dict[str, str]]:
    """The answers the sets offer today, at the published address wherever one exists.

    The published order comes first. An answer NCI added since is left out, and one it dropped keeps its
    legacy address. So does an answer that shares its code with another one and that the published list
    does not name. Where the legacy list is not known, the published list stands for it.
    """
    listed = [member for entry in sets for member in listed_answers(entry, catalogue)]
    if not listed:
        return published
    codes = {text(member.get("code")) for member in listed}
    kept = [value for value in published if text(value.get("code")) in codes]
    offered = labels_by_code(kept)
    stated = labels_by_code(listed)

    def missing(member: dict[str, str]) -> bool:
        code = text(member.get("code"))
        return code not in offered or (len(stated[code]) > len(offered[code])
                                       and text(member["label"]) not in offered[code])

    return distinct(kept + [member for member in listed if missing(member)])


def labels_by_code(values: Iterable[dict[str, str]]) -> dict[str, set[str]]:
    """The answers behind each code. NCI gives some codes to several answers."""
    labels: dict[str, set[str]] = collections.defaultdict(set)
    for value in values:
        labels[text(value.get("code"))].add(text(value["label"]))
    return labels


def removed_answers(field: dict[str, Any], values: list[dict[str, str]],
                    catalogue: dict[str, Any]) -> set[str]:
    """The addresses of the answers the author took out of the list.

    An action identifies an answer by its address in the legacy collection. NCI rewrites the text such an
    address is computed from, so an address that no longer matches is resolved through the answer's code.
    """
    by_code = collections.defaultdict(list)
    for value in values:
        by_code[text(value.get("code"))].append(value["iri"])
    addresses = {value["iri"] for value in values}
    legacy: dict[str, str] = {}
    listed: dict[str, str] = {}
    for value_set in constraints(field).get("valueSets") or []:
        for member in listed_answers(value_set, catalogue):
            legacy[member["id"]] = text(member.get("code"))
            listed[member["id"]] = member["iri"]
    for value in values:
        for key in value.get("legacyIds") or []:
            legacy.setdefault(key, text(value.get("code")))
    removed = set()
    for action in constraints(field).get("actions") or []:
        if action.get("action") != "delete":
            continue
        if action.get("termUri") in addresses:
            removed.add(action["termUri"])
            continue
        key = tail(action.get("termUri"))
        if listed.get(key) in addresses:
            removed.add(listed[key])
            continue
        found = by_code.get(legacy.get(key, "\0"), [])
        if len(found) > 1:
            found = [iri for iri in found if iri not in listed.values()]
        if len(found) == 1:
            removed.add(found[0])
    return removed


def one_term(value_set: dict[str, Any]) -> Optional[dict[str, str]]:
    """A "set" that is one answer of a caDSR domain, stored as a set by mistake."""
    iri = str(value_set.get("uri") or "")
    if re.search(r"/CADSR-VS/[0-9a-f]{40}$", iri) and value_set.get("name"):
        return {"id": tail(iri), "iri": iri, "label": value_set["name"], "code": value_set["name"],
                "source": "CADSR-VS"}
    return None


def decide(field: dict[str, Any], catalogue: dict[str, Any]) -> Optional[dict[str, Any]]:
    """What this field becomes, or None when it needs nothing. Raises Held when no source settles it."""
    decision = decide_rules(field, catalogue)
    default = constraints(field).get("defaultValue")
    if decision is None or not isinstance(default, dict) or not constraints(field).get("valueSets"):
        return decision
    address = translate(default.get("termUri"), default.get("rdfs:label"), constraints(field)["valueSets"],
                        offered_answers(decision, catalogue), catalogue)
    if address is None and decision["mode"] == "inline" and "/CADSR-VS/" not in str(default.get("termUri")):
        address = default.get("termUri")  # one of the field's other sources gave it
    # The server refuses a default the field does not offer, so such a default cannot stay.
    return {**decision, "default": address}


def decide_rules(field: dict[str, Any], catalogue: dict[str, Any]) -> Optional[dict[str, Any]]:
    if "_valueConstraintRef" in field:
        return None
    stated = constraints(field)
    sets = [entry for entry in stated.get("valueSets") or [] if isinstance(entry, dict)]
    legacy = legacy_cde(field, catalogue)
    kept = [entry for entry in sets if from_an_authority(entry)]
    if kept:
        if legacy or len(kept) < len(sets):
            raise Held(f"the field also offers {kept[0].get('name')}, which {kept[0]['sourceSystem']} maintains")
        return None
    if legacy:
        origin = catalogue["legacyFields"][legacy]
        published = catalogue["cdes"].get(str(origin["identifier"])) or {}
        version = newest(published, origin["version"])
        if version is not None:
            cde = f"{origin['identifier']}v{version}"
            target = published[version]
            decision = {"mode": "cde", "cde": cde, "legacy": legacy}
            if not sets:
                return decision
            published = catalogue["domains"][target["domainId"]][target["domainVersion"]]["values"]
            today = current_answers(sets, published, catalogue)
            removed = removed_answers(field, today, catalogue)
            if not removed:
                return decision
            return {**decision, **own_list(target["domainName"], today, removed)}
    if not sets:
        return None

    mixed = any(stated.get(key) for key in SOURCES if key != "valueSets")
    single = [one_term(entry) for entry in sets]
    today, names, domains = [], [], []
    for entry, term in zip(sets, single):
        domain, published = published_domain(entry, catalogue)
        answers_now = [term] if term else current_answers([entry], published, catalogue)
        if not answers_now and not (catalogue["sets"].get(tail(entry.get("uri"))) or {}).get("empty"):
            raise Held(f"no source lists the answers of {entry.get('name') or tail(entry.get('uri'))}")
        if answers_now:
            names.append(set_name(entry, field))
            complete = {value["iri"] for value in published} >= {value["iri"] for value in answers_now}
            domains.append(domain if complete else None)
            today.extend(answers_now)
    today = distinct(today)
    removed = removed_answers(field, today, catalogue)
    if mixed or all(single):
        return {"mode": "inline", "values": [value for value in today if value["iri"] not in removed]}
    if not today:
        raise Held(f"the value set holds no answers: {', '.join(str(entry.get('name')) for entry in sets)}")
    if len(domains) == 1 and domains[0] and not removed:
        return {"mode": "bound", "domain": domains[0]}
    return {"mode": "new", **own_list(" and ".join(dict.fromkeys(names)), today, removed)}


def own_list(name: str, today: list[dict[str, str]], removed: set[str]) -> dict[str, Any]:
    """The rules and the name of a value constraint for what the author kept."""
    kept = [value for value in today if value["iri"] not in removed]
    if not kept:
        raise Held("the author removed every answer")
    return {"own": own_rules(kept), "label": f"{name} ({len(kept)} of {len(today)} answers)" if removed else name}


def set_name(value_set: dict[str, Any], field: dict[str, Any]) -> str:
    """The set's name, or the field's where the set is known only by an identifier."""
    name = str(value_set.get("name") or "").strip()
    if name and not re.fullmatch(r"VD\d+v[\d.]+|[\d.]+|[0-9a-f-]{36}", name):
        return name
    return str(field.get("skos:prefLabel") or field.get("schema:name") or name or tail(value_set.get("uri"))).strip()


def distinct(values: Iterable[dict[str, str]]) -> list[dict[str, str]]:
    seen: dict[str, dict[str, str]] = {}
    for value in values:
        seen.setdefault(value["iri"], value)
    return list(seen.values())


def own_rules(values: list[dict[str, str]]) -> dict[str, Any]:
    """The rules of a value constraint that offers exactly these answers, in this order."""
    return {"datatype": "iri", "values": [
        {"type": "class", "sourceAcronym": LIST_SOURCE, "termIri": value["iri"],
         "termType": "value", "termLabel": value["label"]} for value in values]}


def snapshot(rules: dict[str, Any]) -> dict[str, Any]:
    """The copy of a flat coded constraint's rules that a bound field carries."""
    if set(rules) != {"datatype", "values"} or any(value.get("type") != "class" for value in rules["values"]):
        raise Held("the published value constraint is not a plain list of answers")
    classes = [{"uri": value["termIri"], "source": value["sourceAcronym"], "label": value["termLabel"],
                "prefLabel": value["termLabel"], "type": "Value"} for value in rules["values"]]
    return {"ontologies": [], "valueSets": [], "classes": classes, "branches": []}


# --------------------------------------------------------------------------------------------------
# Answers
# --------------------------------------------------------------------------------------------------


def translate(iri: str, label: Any, sets: list[dict[str, Any]], offered: list[dict[str, str]],
              catalogue: dict[str, Any]) -> Optional[str]:
    """The address the new rules give a stored answer, or None when they do not offer it."""
    if any(value["iri"] == iri for value in offered):
        return iri
    members = [member for entry in sets
               for member in listed_answers(entry, catalogue)
               if member["iri"] == iri or member["id"] == tail(iri)]
    named = [member for member in members if text(member["label"]) == text(label)] or members
    codes = {text(member.get("code")) for member in named}
    exact = {value["iri"] for value in offered if text(label) and text(label) == text(value["label"])}
    if len(codes) == 1:
        found = {value["iri"] for value in offered if text(value.get("code")) in codes}
        stated = labels_by_code(member for entry in sets for member in listed_answers(entry, catalogue))
        # A code that stands for several answers does not say which of them was stored.
        if len(found) == 1 and (found == exact or len(stated[next(iter(codes))]) == 1):
            return found.pop()
    if len(exact) == 1:
        return exact.pop()
    found = exact | {value["iri"] for value in offered if text(label) and text(label) == text(value.get("code"))}
    return found.pop() if len(found) == 1 else None


def offered_answers(decision: dict[str, Any], catalogue: dict[str, Any]) -> list[dict[str, str]]:
    """The answers a converted field offers, or an empty list when it takes none from a list."""
    if decision["mode"] == "inline":
        return decision["values"]
    if decision["mode"] == "bound":
        public, version = decision["domain"].split("v", 1)
        return catalogue["domains"][public][version]["values"]
    if decision["mode"] == "cde":
        public, version = decision["cde"].split("v", 1)
        target = catalogue["cdes"][public][version]
        values = (catalogue["domains"].get(target["domainId"]) or {}).get(
            target["domainVersion"], {}).get("values") or []
    else:
        values = [value for domain in catalogue["domains"].values() for revision in domain.values()
                  for value in revision["values"]]
    if "own" not in decision:
        return values
    wanted = {rule["termIri"]: rule["termLabel"] for rule in decision["own"]["values"]}
    known = {value["iri"]: value for value in values if value["iri"] in wanted}
    listed = {member["iri"]: member for entry in catalogue["sets"].values()
              for member in entry.get("values") or [] if member["iri"] in wanted}
    return [known.get(iri) or listed.get(iri) or {"iri": iri, "label": label} for iri, label in wanted.items()]


# --------------------------------------------------------------------------------------------------
# Converting a document
# --------------------------------------------------------------------------------------------------


def convert_field(field: dict[str, Any], decision: dict[str, Any], catalogue: dict[str, Any],
                  created: dict[str, dict[str, str]]) -> dict[str, Any]:
    """The converted definition. ``created`` identifies the published constraint for each set of own rules."""
    stated = constraints(field)
    sets = stated.get("valueSets") or []
    if decision["mode"] == "inline":
        result = copy.deepcopy(field)
        rules = result["_valueConstraints"]
        rules["valueSets"] = []
        present = {entry.get("uri") for entry in rules.get("classes") or []}
        rules["classes"] = (rules.get("classes") or []) + [
            {"uri": value["iri"], "source": LIST_SOURCE, "label": value["label"],
             "prefLabel": value["label"], "type": "Value"}
            for value in decision["values"] if value["iri"] not in present]
        gone = {tail(entry.get("uri")) for entry in sets}
        if "actions" in rules:
            rules["actions"] = [action for action in rules["actions"] if action.get("action") != "move"
                                and tail(action.get("sourceUri")) not in gone]
        set_default(rules, stated, decision)
        return result

    if decision["mode"] == "cde":
        public, version = decision["cde"].split("v", 1)
        result = copy.deepcopy(catalogue["cdes"][public][version]["field"])
        for key in AUTHORED:
            if key in field:
                result[key] = copy.deepcopy(field[key])
            else:
                result.pop(key, None)
        if field.get("@id") != decision["legacy"]:
            result["pav:derivedFrom"] = result["@id"]
            for key in IDENTITY:
                if key in field:
                    result[key] = copy.deepcopy(field[key])
                else:
                    result.pop(key, None)
    else:
        result = copy.deepcopy(field)
        result.pop("_valueConstraints", None)

    if "own" in decision:
        target = created[digest(decision["own"])]
        result["_valueConstraints"] = snapshot(decision["own"])
        result["_valueConstraintRef"] = {"id": target["id"], "version": target["version"]}
    elif decision["mode"] == "bound":
        public, version = decision["domain"].split("v", 1)
        source = catalogue["domains"][public][version]
        result["_valueConstraints"] = snapshot(source["rules"])
        result["_valueConstraintRef"] = {"id": source["id"], "version": source["version"]}
    result["schema:schemaVersion"] = MODEL_VERSION

    rules = result["_valueConstraints"]
    for key in FIELD_LOCAL:
        if key == "defaultValue" and "default" in decision:
            set_default(rules, stated, decision)
        elif stated.get(key) not in (None, "", False):
            rules[key] = copy.deepcopy(stated[key])
        elif key != "requiredValue":
            rules.pop(key, None)
    rules["requiredValue"] = bool(stated.get("requiredValue"))
    return result


def set_default(rules: dict[str, Any], stated: dict[str, Any], decision: dict[str, Any]) -> None:
    if decision.get("default"):
        rules["defaultValue"] = {**stated["defaultValue"], "termUri": decision["default"]}
    elif "default" in decision:
        rules.pop("defaultValue", None)


def value_at(document: Any, pointer: str) -> Any:
    return repair.value_at(document, pointer)


def replace_at(document: Any, pointer: str, value: Any) -> Any:
    if not pointer:
        return value
    parent, _, name = pointer.rpartition("/")
    value_at(document, parent)[name.replace("~1", "/").replace("~0", "~")] = value
    return document


def ancestors(pointer: str) -> Iterator[str]:
    """The pointers of the artifacts that contain the one at ``pointer``, the root included."""
    while pointer:
        pointer = pointer[:-len("/items")] if pointer.endswith("/items") else pointer
        pointer = pointer.rsplit("/properties/", 1)[0]
        yield pointer


def convert(document: Any, decisions: dict[str, dict[str, Any]], catalogue: dict[str, Any],
            created: dict[str, dict[str, str]]) -> Any:
    """The whole converted document. Holds nothing back: a field that is held has no decision."""
    result = copy.deepcopy(document)
    for pointer, decision in decisions.items():
        converted = convert_field(value_at(document, pointer), decision, catalogue, created)
        result = replace_at(result, pointer, converted)
        if "_valueConstraintRef" in converted or converted.get("schema:schemaVersion") == MODEL_VERSION:
            for container in ancestors(pointer):
                value_at(result, container)["schema:schemaVersion"] = MODEL_VERSION
    difference = unexpected_difference(document, result, decisions)
    if difference is not None:
        raise repair.InvariantFailed(f"unexpected difference at {difference}")
    return result


def unexpected_difference(before: Any, after: Any, decisions: dict[str, Any]) -> Optional[str]:
    """Anything changed besides the decided fields and the model version of what contains them.

    Within a decided field, what its author chose has to survive too.
    """
    containers = {f"{container}/schema:schemaVersion" for pointer in decisions for container in ancestors(pointer)}
    for path, _, _ in repair.differences(before, after):
        if path in containers or any(path == pointer or path.startswith(pointer + "/") for pointer in decisions):
            continue
        return path
    for pointer, decision in decisions.items():
        old, new = value_at(before, pointer), value_at(after, pointer)
        for key in AUTHORED + (IDENTITY if old.get("@id") != decision.get("legacy") else ()):
            if old.get(key) != new.get(key):
                return f"{pointer}/{key}"
        if constraints(new).get("valueSets"):
            return f"{pointer}/_valueConstraints/valueSets"
        for key in ("requiredValue", "recommendedValue", "multipleChoice"):
            if bool(constraints(old).get(key)) != bool(constraints(new).get(key)):
                return f"{pointer}/_valueConstraints/{key}"
        was, now = constraints(old).get("defaultValue"), constraints(new).get("defaultValue")
        if "default" in decision:
            was = {**was, "termUri": decision["default"]} if decision["default"] else None
        if was != now:
            return f"{pointer}/_valueConstraints/defaultValue"
    return None


def answers(node: Any, route: tuple[str, ...], pointer: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    if isinstance(node, list):
        for index, item in enumerate(node):
            yield from answers(item, route, f"{pointer}/{index}")
    elif not route:
        if isinstance(node, dict) and node.get("@id"):
            yield pointer, node
    elif isinstance(node, dict) and route[0] in node:
        yield from answers(node[route[0]], route[1:], f"{pointer}/{rest.json_pointer_component(route[0])}")


def convert_instance(instance: Any, template: Any, decisions: dict[str, dict[str, Any]],
                     catalogue: dict[str, Any]) -> tuple[Any, list[dict[str, str]], list[dict[str, str]]]:
    """The instance with each answer at its new address, the replacements, and the answers not offered."""
    result, replaced, unmatched = copy.deepcopy(instance), [], []
    for pointer, route, field in fields(template):
        decision = decisions.get(pointer)
        if decision is None or not constraints(field).get("valueSets"):
            continue
        offered = offered_answers(decision, catalogue)
        for path, answer in answers(instance, route):
            address = translate(answer["@id"], answer.get("rdfs:label"), constraints(field)["valueSets"],
                                offered, catalogue)
            note = {"path": path, "label": str(answer.get("rdfs:label")), "from": answer["@id"]}
            if address is None:
                # A mixed field also takes answers from its branches and ontologies.
                if decision["mode"] != "inline" or any(
                        answer["@id"] == member["iri"] or tail(answer["@id"]) == member["id"]
                        for entry in constraints(field)["valueSets"] for member in listed_answers(entry, catalogue)):
                    unmatched.append(note)
            elif address != answer["@id"]:
                value_at(result, path)["@id"] = address
                replaced.append({**note, "to": address})
    expected = {item["path"] + "/@id" for item in replaced}
    changed = {path for path, _, _ in repair.differences(instance, result)}
    if changed != expected:
        raise repair.InvariantFailed(f"unexpected difference at {sorted(changed ^ expected)[0]}")
    return result, replaced, unmatched


# --------------------------------------------------------------------------------------------------
# The plan
# --------------------------------------------------------------------------------------------------


def plan_documents(documents: Iterable[tuple[str, Any]], catalogue: dict[str, Any]) -> dict[str, Any]:
    """Every decision, for schema artifacts first and then the instances of the templates that change."""
    schemas, instances, held, wanted, defaults, kept = {}, [], [], {}, [], []
    pending = []
    for kind, document in documents:
        if kind == "instance":
            pending.append(document)
            continue
        decisions = {}
        for pointer, _, field in fields(document):
            try:
                decision = decide(field, catalogue)
            except Held as reason:
                held.append({"type": kind, "id": document["@id"], "name": document.get("schema:name"),
                             "path": pointer, "reason": str(reason)})
                continue
            if decision is None:
                if any(map(from_an_authority, constraints(field).get("valueSets") or [])):
                    kept.append({"type": kind, "id": document["@id"], "name": document.get("schema:name"),
                                 "path": pointer})
                continue
            decisions[pointer] = decision
            if "default" in decision and decision["default"] is None:
                defaults.append({"type": kind, "id": document["@id"], "name": document.get("schema:name"),
                                 "path": pointer, "default": constraints(field)["defaultValue"]})
            if "own" in decision:
                wanted.setdefault(digest(decision["own"]), {"name": decision["label"], "rules": decision["own"]})
        if decisions:
            schemas[document["@id"]] = {"type": kind, "name": document.get("schema:name"),
                                        "status": document.get("bibo:status"), "digest": digest(document),
                                        "decisions": decisions, "document": document}
    for document in pending:
        schema = schemas.get(document.get("schema:isBasedOn"))
        if schema is None:
            continue
        _, replaced, unmatched = convert_instance(document, schema["document"], schema["decisions"], catalogue)
        if replaced or unmatched:
            instances.append({"id": document["@id"], "template": document["schema:isBasedOn"],
                              "digest": digest(document), "replaced": replaced, "unmatched": unmatched})
    for number, name in enumerate_names(wanted):
        wanted[number]["name"] = name
    return {"format": "cedar-retire-value-sets/1", "catalogue": digest(catalogue), "constraints": wanted,
            "schemas": {iri: {key: value for key, value in entry.items() if key != "document"}
                        for iri, entry in schemas.items()},
            "instances": instances, "held": held, "defaultsRemoved": defaults, "kept": kept}


def enumerate_names(wanted: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    """Distinct names, so two selections from one list can be told apart."""
    uses = collections.Counter(entry["name"] for entry in wanted.values())
    seen: collections.Counter = collections.Counter()
    result = []
    for key, entry in wanted.items():
        seen[entry["name"]] += 1
        suffix = f", list {seen[entry['name']]}" if uses[entry["name"]] > 1 else ""
        result.append((key, entry["name"] + suffix))
    return result


def report(plan: dict[str, Any]) -> str:
    modes = collections.Counter(decision["mode"] + ("+new" if decision["mode"] == "cde" and "own" in decision else "")
                                for entry in plan["schemas"].values() for decision in entry["decisions"].values())
    kinds = collections.Counter((entry["type"], str(entry["status"]).split(":")[-1])
                                for entry in plan["schemas"].values())
    return "\n".join([
        "Artifacts to change: " + ", ".join(f"{count} {status} {kind}" for (kind, status), count in sorted(kinds.items())),
        "Fields: " + ", ".join(f"{count} {mode}" for mode, count in sorted(modes.items())),
        f"New value constraints: {len(plan['constraints'])}",
        f"Instances with an answer to re-address: {sum(bool(entry['replaced']) for entry in plan['instances'])} "
        f"({sum(len(entry['replaced']) for entry in plan['instances'])} answers)",
        f"Answers the new rules do not offer, left as stored: "
        f"{sum(len(entry['unmatched']) for entry in plan['instances'])}",
        f"Defaults removed, because the field does not offer them: {len(plan['defaultsRemoved'])}",
        f"Fields held: {len(plan['held'])}",
        f"Fields left on a value set another authority maintains: {len(plan['kept'])}",
    ])


# --------------------------------------------------------------------------------------------------
# The catalogue
# --------------------------------------------------------------------------------------------------


def build_catalogue(ledger: dict[str, Any], crosswalk: dict[str, Any], members: dict[str, Any],
                    legacy_fields: dict[str, Any], needed: dict[str, set[str]], read) -> dict[str, Any]:
    """Everything the decisions rest on: the new CDEs and domains in reach, and the legacy lists.

    ``needed`` holds the public identifiers of the CDEs and value domains the artifacts state. ``read`` gets
    a stored artifact by collection and IRI.
    """
    cdes: dict[str, dict[str, Any]] = collections.defaultdict(dict)
    keys = set()
    for entry in ledger["fields"].values():
        if entry["cdePublicId"] in needed["cdes"] and entry.get("stage") == "verified":
            cdes[entry["cdePublicId"]][entry["cdeVersion"]] = {"fieldId": entry["fieldId"],
                                                               "constraintId": entry.get("constraintId")}
    by_constraint = {entry["constraintId"]: key for key, entry in ledger["domains"].items()}
    for versions in cdes.values():
        for target in versions.values():
            if target["constraintId"] in by_constraint:
                keys.add(by_constraint[target["constraintId"]])
    keys |= {key for key, entry in ledger["domains"].items()
             if entry["publicId"] in needed["domains"] and entry.get("status") == "published"}
    domains: dict[str, dict[str, Any]] = collections.defaultdict(dict)
    for key in sorted(keys):
        entry = ledger["domains"][key]
        source = read("value-constraints", entry["constraintId"])
        rules = source["_valueConstraints"]
        codes = {item["iri"]: item for item in (crosswalk["domains"].get(key) or {}).get("entries") or []}
        domains[entry["publicId"]][entry["version"]] = {
            "id": source["@id"], "version": source["pav:version"], "name": source["schema:name"], "rules": rules,
            "values": [{"iri": rule["termIri"], "label": rule["termLabel"], "source": rule["sourceAcronym"],
                        "code": (codes.get(rule["termIri"]) or {}).get("code") or rule["termLabel"],
                        "legacyIds": (codes.get(rule["termIri"]) or {}).get("legacyValueIds") or []}
                       for rule in rules.get("values") or [] if rule.get("type") == "class"]}
    for versions in cdes.values():
        for target in versions.values():
            key = by_constraint.get(target["constraintId"])
            target["field"] = read("template-fields", target["fieldId"])
            target["domainId"] = ledger["domains"][key]["publicId"] if key else None
            target["domainVersion"] = ledger["domains"][key]["version"] if key else None
            target["domainName"] = domains[target["domainId"]][target["domainVersion"]]["name"] if key else None
    return {"format": "cedar-value-set-catalogue/1", "cdes": dict(cdes), "domains": dict(domains),
            "sets": legacy_sets(members), "legacyFields": legacy_fields}


def legacy_sets(members: dict[str, Any]) -> dict[str, Any]:
    """The answers of each legacy set, by the last segment of the set's address.

    Two answers of one set can share a concept's address. Each then takes the address its own collection
    gives it, so that both stay selectable.
    """
    result = {}
    for iri, entry in members.items():
        listed = entry.get("values")
        if listed is None:
            continue
        shared = collections.Counter(member["iri"] for member in listed)
        result[tail(iri)] = {"empty": not listed, "values": [
            {**member, "iri": member["ownIri"] if shared[member["iri"]] > 1 and member.get("ownIri") else member["iri"]}
            for member in listed]}
    return result


# --------------------------------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------------------------------


class Client(repair.RepairClient):
    """The repair client, plus creating and publishing a value constraint."""

    def send(self, method: str, path: str, body: Any, etag: Optional[str] = None) -> tuple[Any, Optional[str]]:
        headers = {"Authorization": f"apiKey {self.api_key}", "Accept": "application/json",
                   "Content-Type": "application/json"}
        if etag:
            headers["If-Match"] = etag
        request = urllib.request.Request(self.server + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                         headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                payload = response.read()
                return (json.loads(payload) if payload else None), response.headers.get("ETag")
        except urllib.error.HTTPError as error:
            detail = error.read(600).decode("utf-8", errors="replace")
            raise rest.ResponseError(f"{method} {path.split('?')[0]} returned {error.code}: {detail}") from None


def escape(iri: str) -> str:
    return urllib.parse.quote(iri, safe="")


def publish_constraints(client: Client, wanted: dict[str, dict[str, Any]], folder: str, ledger_path: Path
                        ) -> dict[str, dict[str, str]]:
    """Create and publish each value constraint once. The ledger lets a stopped run continue."""
    ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else {}

    def save() -> None:
        ledger_path.write_text(json.dumps(ledger, indent=1))

    for key, entry in wanted.items():
        state = ledger.get(key)
        if state is None:
            body = {"@id": None, "@type": CORE + "ValueConstraint", "@context": CONSTRAINT_CONTEXT,
                    "schema:name": entry["name"], "schema:description": "The answers a field offered through a legacy value set.",
                    "schema:schemaVersion": MODEL_VERSION, "_valueConstraints": entry["rules"]}
            created, _ = client.send("POST", f"/value-constraints?folder_id={escape(folder)}", body)
            state = ledger[key] = {"id": created["@id"], "status": "draft"}
            save()
        if state["status"] != "published":
            path = f"/value-constraints/{escape(state['id'])}"
            stored, etag = client.get_with_etag(path)
            if stored.get("bibo:status") != "bibo:published":
                if digest(stored["_valueConstraints"]) != key:
                    raise RuntimeError(f"draft {state['id']} does not hold the planned rules")
                client.send("PATCH", path + "/publication", {"newVersion": "1.0.0"}, etag)
                stored, _ = client.get_with_etag(path)
            if stored.get("bibo:status") != "bibo:published" or digest(stored["_valueConstraints"]) != key:
                raise RuntimeError(f"{state['id']} did not read back as published with the planned rules")
            state.update(status="published", version=stored["pav:version"])
            save()
    return ledger


def write_document(client: Client, validate, work: Path, kind: str, iri: str, planned: str, build, apply: bool
                   ) -> dict[str, Any]:
    """One conditional replacement, or a report of what it would be."""
    ref = rest.ArtifactRef(kind, iri, "")
    path = rest.typed_artifact_path(ref)
    record: dict[str, Any] = {"type": kind, "id": iri}
    stored, etag = client.get_with_etag(path)
    if digest(stored) != planned:
        return {**record, "outcome": "changed-since-plan"}
    candidate = build(stored)
    valid_before, _ = validate(ref, stored)
    valid, explanation = validate(ref, candidate)
    if not valid and valid_before:
        return {**record, "outcome": "invalid", "detail": explanation}
    record["alreadyInvalid"] = not valid_before
    if not apply:
        return {**record, "outcome": "would-convert"}
    repair.save_preimage(work / "preimages", ref, stored, etag)
    client.put_verbatim(path, candidate, etag)
    back, _ = client.get_with_etag(path)
    difference = next(repair.differences(candidate, back), None)
    if difference is not None:
        raise repair.ReadbackFailed(f"{iri} differs from what was written at {difference[0]}")
    details = client.get_json(path + "/details")
    drift = repair.modification_provenance_difference(candidate, details)
    return {**record, "outcome": "converted", "digest": digest(back), **({"provenance": drift} if drift else {})}


def restore_document(client: Client, kind: str, iri: str, converted: str, work: Path, apply: bool) -> str:
    """Put back the body saved before conversion, unless the document changed since."""
    ref = rest.ArtifactRef(kind, iri, "")
    path = rest.typed_artifact_path(ref)
    saved = json.loads(repair.preimage_path(work / "preimages", ref).read_text(encoding="utf-8"))["artifact"]
    stored, etag = client.get_with_etag(path)
    if digest(stored) == digest(saved):
        return "already restored"
    if digest(stored) != converted:
        return "changed since conversion"
    if not apply:
        return "would restore"
    # The server refuses a write that drops a field's value constraint unless the request says so.
    detach = "" if kind == "instance" else "&detach_bindings=true"
    client.send("PUT", f"{path}?verbatim=true{detach}", saved, etag)
    back, _ = client.get_with_etag(path)
    if digest(back) != digest(saved):
        raise repair.ReadbackFailed(f"{iri} differs from its saved body")
    return "restored"


def run_restore(arguments: argparse.Namespace) -> int:
    work, client = Path(arguments.work), connect(arguments)
    records = [json.loads(line) for line in (work / "records.jsonl").read_text().splitlines()]
    converted = {record["id"]: record for record in records if record["outcome"] == "converted"}
    outcomes: collections.Counter = collections.Counter()
    # Instances were converted last, so they go back first.
    for record in reversed(list(converted.values())):
        outcome = restore_document(client, record["type"], record["id"], record["digest"], work, arguments.apply)
        outcomes[outcome] += 1
        if outcome == "changed since conversion":
            print(f"! {record['type']} {record['id']} {outcome}, left as it is")
    print(f"{len(converted)} documents: {dict(outcomes)}")
    return 1 if outcomes["changed since conversion"] else 0


def run_apply(arguments: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    plan = json.loads(Path(arguments.plan).read_text())
    catalogue = json.loads(Path(arguments.catalogue).read_text())
    if plan["catalogue"] != digest(catalogue):
        parser.error("the plan was made from another catalogue")
    work = Path(arguments.work)
    work.mkdir(parents=True, exist_ok=True)
    client = connect(arguments)
    if arguments.apply:
        created = publish_constraints(client, plan["constraints"], arguments.folder, work / "constraints.json")
    else:
        created = {key: {"id": "https://repo.metadatacenter.org/value-constraints/00000000-0000-0000-0000-000000000000",
                         "version": "1.0.0"} for key in plan["constraints"]}
    java, classpath = audit.resolve_toolchain(arguments, parser)
    bridge = audit.ValidationBridge(java, classpath, audit.BRIDGE_SOURCE, 400, "3g", work / "java.log", 120)
    bridge.start()
    resolver = audit.TemplateResolver(client, bridge, 400)
    records_path = work / ("records.jsonl" if arguments.apply else "dry-run.jsonl")
    done = {json.loads(line)["id"] for line in records_path.read_text().splitlines()
            if json.loads(line)["outcome"] == "converted"} if arguments.apply and records_path.exists() else set()
    outcomes: collections.Counter = collections.Counter({"already converted": len(done)} if done else {})
    templates: dict[str, Any] = {}

    def validate(ref: rest.ArtifactRef, document: Any) -> tuple[bool, str]:
        return repair.validate(bridge, resolver, ref, document)

    def build_schema(entry: dict[str, Any]):
        def build(stored: Any) -> Any:
            templates[stored["@id"]] = stored
            return convert(stored, entry["decisions"], catalogue, created)
        return build

    def build_instance(entry: dict[str, Any]):
        def build(stored: Any) -> Any:
            template = templates.get(entry["template"])
            if template is None:
                # An earlier run converted the template, so its stored body before that is the backup.
                backup = repair.preimage_path(work / "preimages", rest.ArtifactRef("template", entry["template"], ""))
                saved = json.loads(backup.read_text())
                template = saved.get("artifact", saved)
            return convert_instance(stored, template, plan["schemas"][entry["template"]]["decisions"], catalogue)[0]
        return build

    jobs = [(entry["type"], iri, entry["digest"], build_schema(entry)) for iri, entry in plan["schemas"].items()]
    jobs += [("instance", entry["id"], entry["digest"], build_instance(entry)) for entry in plan["instances"]
             if entry["replaced"]]
    try:
        with records_path.open("a" if arguments.apply else "w", encoding="utf-8") as stream:
            for number, (kind, iri, planned, build) in enumerate(jobs, 1):
                if iri in done:
                    continue
                try:
                    record = write_document(client, validate, work, kind, iri, planned, build, arguments.apply)
                except (Held, repair.InvariantFailed, rest.ResponseError) as error:
                    record = {"type": kind, "id": iri, "outcome": "refused", "detail": str(error)[:700]}
                outcomes[record["outcome"]] += 1
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
                if number % 50 == 0:
                    print(f"{number}/{len(jobs)} {dict(outcomes)}", flush=True)
    finally:
        bridge.close()
    print(f"{len(jobs)} documents: {dict(outcomes)}")
    return 0 if set(outcomes) <= {"converted", "would-convert", "already converted"} else 1


# --------------------------------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------------------------------


def connect(arguments: argparse.Namespace) -> Client:
    key = Path(arguments.api_key_file).expanduser().read_text().strip()
    return Client(arguments.server, key, ca_file=arguments.ca_file, allow_http=arguments.allow_http)


def stored_documents(arguments: argparse.Namespace, client: Optional[Client]) -> Iterator[tuple[str, Any]]:
    """Schema artifacts, then instances, from a snapshot or from the server by identifier."""
    if arguments.ids:
        listed = json.loads(Path(arguments.ids).read_text())
        for kind in ("template", "element", "field", "instance"):
            for iri in listed.get(kind, []):
                yield kind, client.get_with_etag(rest.typed_artifact_path(rest.ArtifactRef(kind, iri, "")))[0]
        return
    from cedar_snapshot import Snapshot
    archive = Snapshot(Path(arguments.snapshot)) if arguments.snapshot != "latest" else Snapshot.latest()
    for kinds in (["template", "element", "field"], ["instance"]):
        for entry, body in archive.artifacts(kinds):
            yield entry["type"], json.loads(body)


def in_scope(documents: Iterable[tuple[str, Any]], legacy_fields: dict[str, Any]) -> Iterator[tuple[str, Any]]:
    """Everything except the legacy importer's own fields, which are deleted rather than converted."""
    for kind, document in documents:
        if kind != "field" or document.get("@id") not in legacy_fields:
            yield kind, document


def needed_identifiers(documents: Iterable[tuple[str, Any]], legacy_fields: dict[str, Any]) -> dict[str, set[str]]:
    needed: dict[str, set[str]] = {"cdes": set(), "domains": set()}
    for kind, document in documents:
        if kind == "instance":
            break
        for _, _, field in fields(document):
            legacy = legacy_cde(field, {"legacyFields": legacy_fields})
            if legacy:
                needed["cdes"].add(str(legacy_fields[legacy]["identifier"]))
            for entry in constraints(field).get("valueSets") or []:
                match = DOMAIN.search(str(entry.get("uri") or ""))
                if match:
                    needed["domains"].add(match.group(1))
    return needed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    stages = parser.add_subparsers(dest="stage", required=True)
    for name in ("catalogue", "plan", "apply", "restore"):
        stage = stages.add_parser(name)
        stage.add_argument("--server", default=rest.DEFAULT_SERVER)
        stage.add_argument("--api-key-file")
        stage.add_argument("--ca-file")
        stage.add_argument("--allow-http", action="store_true", help="allow plain HTTP, for a local test server")
        if name in ("catalogue", "plan"):
            stage.add_argument("--snapshot", default="latest", help="a snapshot archive (default: the newest)")
            stage.add_argument("--ids", help="read these artifacts from --server instead: a JSON object of "
                                             "identifier lists by type")
            stage.add_argument("--out", required=True)
        if name == "catalogue":
            stage.add_argument("--ledger", required=True, help="the direct importer's ledger.json")
            stage.add_argument("--crosswalk", required=True, help="the direct importer's crosswalk.json")
            stage.add_argument("--members", required=True, help="the answers of each legacy value set, by address")
            stage.add_argument("--legacy-fields", required=True,
                               help="the legacy importer's fields: identifier and version by address")
        elif name != "restore":
            stage.add_argument("--catalogue", required=True)
        if name in ("apply", "restore"):
            stage.add_argument("--work", required=True, help="records, pre-images and the constraint ledger")
            stage.add_argument("--apply", action="store_true", help="write; otherwise report")
        if name == "apply":
            stage.add_argument("--plan", required=True)
            stage.add_argument("--folder", required=True, help="the folder for the new value constraints")
            stage.add_argument("--java")
            stage.add_argument("--classpath")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.stage != "plan" and not arguments.api_key_file or getattr(arguments, "ids", None) and not arguments.api_key_file:
        parser.error("--api-key-file is required to read or write a server")
    if arguments.stage == "apply":
        return run_apply(arguments, parser)
    if arguments.stage == "restore":
        return run_restore(arguments)
    client = connect(arguments) if arguments.api_key_file else None
    if arguments.stage == "catalogue":
        legacy_fields = json.loads(Path(arguments.legacy_fields).read_text())
        needed = needed_identifiers(in_scope(stored_documents(arguments, client), legacy_fields), legacy_fields)
        catalogue = build_catalogue(
            json.loads(Path(arguments.ledger).read_text()), json.loads(Path(arguments.crosswalk).read_text()),
            json.loads(Path(arguments.members).read_text()), legacy_fields, needed,
            lambda collection, iri: client.get_json(f"/{collection}/{escape(iri)}"))
        Path(arguments.out).write_text(json.dumps(catalogue, ensure_ascii=False))
        print(f"CDEs: {len(catalogue['cdes'])} of {len(needed['cdes'])} have a published replacement; "
              f"value domains: {len(catalogue['domains'])}; legacy sets: {len(catalogue['sets'])}")
        return 0
    catalogue = json.loads(Path(arguments.catalogue).read_text())
    plan = plan_documents(in_scope(stored_documents(arguments, client), catalogue["legacyFields"]), catalogue)
    Path(arguments.out).write_text(json.dumps(plan, ensure_ascii=False, indent=1))
    print(report(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
