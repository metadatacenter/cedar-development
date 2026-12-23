#!/usr/bin/env python3
"""Derive the reduced resource reference from the shared value-constraint model.

A coded value-constraint entry identifies a class, a branch or an ontology and also describes it. The
reference that the terminology server's resource endpoints take keeps the identifying keys and drops
the rest. This tool projects those keys out of cedar-model-validation-library's coded entry schemas,
prints the endpoint definitions as JSON, and with --check compares the server schema and both browser copies.

The endpoints also take `property` and `valueSet` references, which the coded entries do not define.
The endpoint uses the shape of `class` for `property`, and
`valueSet` the shape of `branch`.

It reads local files only and writes none.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

CEDAR_HOME = Path(__file__).resolve().parents[3]
MODEL = CEDAR_HOME / "cedar-model-validation-library" / "schema"

ITEMS = {
    "class": "codedClassConstraintItem",
    "branch": "codedBranchConstraintItem",
    "ontology": "codedOntologyConstraintItem",
}
VERSION = "valueConstraintTerminologyVersion"

REFERENCE_KEYS = ("type", "sourceSystem", "sourceAcronym", "sourceIri", "version", "termIri", "termBaseIri")
# Every other key of an entry is listed, so a key added to the model fails the derivation until
# someone decides whether a reference carries it.
OMITTED_KEYS = frozenset({
    "sourceName", "sourceUri", "termType", "termLabel", "termDisplayLabel", "termBaseLabel",
    "termMaxDepth", "termCount", "operator", "links",
})
SERVER = CEDAR_HOME / "cedar-terminology-server"
ENDPOINT = SERVER / "cedar-terminology-server-core/src/main/resources/contracts/terminology-links.schema.json"
BROWSERS = (
    CEDAR_HOME / "cedar-embeddable-editor/src/app/modules/shared/models/generated/terminology-links.ts",
    CEDAR_HOME / "cedar-embeddable-value-constraint-designer/src/app/search/generated/terminology-links.ts",
)


def load_definitions(path):
    """The coded entry and version schemas, from the schema fragments or from a merged meta-schema."""
    path = Path(path)
    names = [*ITEMS.values(), VERSION]
    if path.is_dir():
        return {name: json.loads((path / f"{name}.json").read_text(encoding="utf-8")) for name in names}
    merged = json.loads(path.read_text(encoding="utf-8"))["definitions"]
    return {name: merged[name] for name in names}


def _target(ref):
    """The definition a `$ref` identifies, in the fragments' form or the merged form."""
    return ref.rsplit("/", 1)[-1].removeprefix("file:").removesuffix(".json")


def derive(definitions):
    """The reference schema, with one closed object per kind the coded entries define."""
    kinds = {}
    for kind, name in ITEMS.items():
        item = definitions[name]
        properties = item["properties"]
        unknown = sorted(properties.keys() - set(REFERENCE_KEYS) - OMITTED_KEYS)
        if unknown:
            raise ValueError(f"{name}: decide whether a reference carries {', '.join(unknown)}")
        if item.get("additionalProperties") is not False:
            raise ValueError(f"{name}: expected a closed object")
        if properties["type"].get("enum") != [kind]:
            raise ValueError(f"{name}: expected the type {kind}")
        if _target(properties["version"].get("$ref", "")) != VERSION:
            raise ValueError(f"{name}: expected its version to be {VERSION}")
        shape = {key: properties[key] for key in REFERENCE_KEYS if key in properties}
        shape["version"] = {"$ref": "#/definitions/constraintVersion"}
        kinds[kind] = {
            "type": "object",
            "properties": shape,
            "required": [key for key in item["required"] if key in shape],
            "additionalProperties": False,
        }
    return {
        "$schema": "http://json-schema.org/draft-04/schema#",
        "description": "A class, branch or ontology reference, derived from the coded value-constraint entries.",
        "definitions": {"constraintVersion": definitions[VERSION], **kinds},
        "oneOf": [{"$ref": f"#/definitions/{kind}"} for kind in kinds],
    }


def endpoint_definitions(schema):
    """Project the draft-04 model onto the endpoint's draft-07 definitions.

    The endpoint accepts IRIs, including non-ASCII characters. Preserve its two additional
    resource types and the existing choice between the literal latest and a version object.
    """
    definitions = schema["definitions"]
    variants = definitions["constraintVersion"]["oneOf"]
    versions = [node for node in variants if node.get("type") == "object"]
    if (len(variants) != 2 or len(versions) != 1
            or {"type": "string", "enum": ["latest"]} not in variants):
        raise ValueError("Review the endpoint representation of the version selector")
    objects = []
    for kind, names in (("class", ["class", "property"]), ("branch", ["branch", "valueSet"]),
                        ("ontology", ["ontology"])):
        node = definitions[kind]
        props = dict(node["properties"])
        props["type"] = {"enum": names}
        props["version"] = {"oneOf": [{"$ref": "#/$defs/ConstraintVersion"}, {"const": "latest"}]}
        for name in ("sourceIri", "termIri", "termBaseIri"):
            if name in props:
                if props[name].get("format") != "uri":
                    raise ValueError(f"Review the endpoint format of {name}")
                props[name] = {**props[name], "format": "iri"}
        objects.append({**node, "properties": props})
    return {"ConstraintVersion": versions[0], "ConstraintReference": {"oneOf": objects}}


def check_endpoint(expected, path):
    actual = json.loads(path.read_text(encoding="utf-8"))["$defs"]
    for name, node in expected.items():
        if actual.get(name) != node:
            raise ValueError(f"{path}: {name} differs from the shared model")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", type=Path, default=MODEL, help="schema directory or merged meta-schema")
    parser.add_argument("--check", action="store_true", help="check server and generated clients without writing")
    args = parser.parse_args(argv)
    expected = endpoint_definitions(derive(load_definitions(args.model)))
    if not args.check:
        print(json.dumps(expected, indent=2))
        return
    check_endpoint(expected, ENDPOINT)
    subprocess.run([sys.executable, str(SERVER / "tools/generate-terminology-types.py"),
                    "--check", *map(str, BROWSERS)], check=True)


if __name__ == "__main__":
    main()
