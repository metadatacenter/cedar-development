#!/usr/bin/env python3
"""Materialize pinned HL7 ValueSets or verify them offline. No terminology calls."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

HOME = Path(os.environ.get("CEDAR_HOME", Path(__file__).resolve().parents[3]))
CONTRACT = HOME / "cedar-test-artifacts/contracts/fhir"
CACHE = HOME / ".cedar/corpora/fhir"
FIELDS = ("publisher", "contact", "author", "reviewer", "editor", "endorser",
          "approvalDate", "lastReviewDate", "relatedArtifact", "copyright", "expansion")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode()


def read(path):
    return json.loads(path.read_bytes())


def describe(value):
    """Count stored operands, independent of whether their membership can be resolved."""
    if value.get("resourceType") != "ValueSet" or not value.get("url") or not value.get("version"):
        raise ValueError("Expected a ValueSet with a canonical URL and business version")
    compose = value.get("compose", {})
    includes = compose.get("include", [])
    excludes = compose.get("exclude", [])
    groups = includes + excludes
    return {
        "canonical": value["url"], "version": value["version"],
        "includes": len(includes), "excludes": len(excludes),
        "listed_codes": sum(len(g.get("concept", [])) for g in includes),
        "references": sum(len(g.get("valueSet", [])) for g in groups),
        "operators": [f["op"] for g in groups for f in g.get("filter", [])],
        "system_versions": [g["version"] for g in groups if "version" in g],
        "fields": [field for field in FIELDS if value.get(field)],
    }


def check(label, actual, expected):
    if actual != expected:
        raise ValueError(f"{label}: expected {expected}, found {actual}")


def fixtures(contract):
    vs = contract / "value-sets"
    names = sorted(p.name for p in (vs / "synthetic").glob("*.json"))
    if not names:
        raise ValueError(f"No synthetic cases under {vs}")
    check("expected fixtures", sorted(p.name for p in (vs / "expected").glob("*.json")), names)
    for name in names:
        check(name, describe(read(vs / "synthetic" / name)), read(vs / "expected" / name))
    return len(names)


def archive(cache, spec, offline):
    digest = spec["sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid package SHA-256")
    path = cache / "packages" / (digest + ".tgz")
    if not path.exists():
        if offline:
            raise ValueError(f"Missing {path}. Run build online first.")
        url = spec["url"]
        if not url.startswith(("https://hl7.org/fhir/", "https://terminology.hl7.org/")):
            raise ValueError(f"Unexpected HL7 package URL {url}")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent) as temp:
            subprocess.run(["curl", "-q", "--fail", "--silent", "--show-error", "--location",
                            "--proto", "=https", "--max-time", "120", "--retry", "2",
                            "--output", temp.name, url], check=True)
            check(url, sha(Path(temp.name).read_bytes()), digest)
            # Link verified bytes without replacing an existing archive.
            os.link(temp.name, path)
    check(path, sha(path.read_bytes()), digest)
    return path


def members(path, spec):
    """Never unpack arbitrary archive paths. Ignore examples and nested package folders."""
    with tarfile.open(path, "r:gz") as tar:
        metadata = [m for m in tar if m.name == "package/package.json"]
        if len(metadata) != 1 or not metadata[0].isfile():
            raise ValueError(f"Invalid package metadata in {path}")
        package = json.load(tar.extractfile(metadata[0]))
        for key in ("name", "version"):
            check(f"{path} {key}", package[key], spec[key])
        check(f"{path} FHIR version", package["fhirVersions"], [spec["fhirVersion"]])
        seen = set()
        for entry in tar:
            if not re.fullmatch(r"package/ValueSet-[^/]*\.json", entry.name):
                continue
            if not entry.isfile() or entry.name in seen:
                raise ValueError(f"Invalid or duplicate member {entry.name}")
            seen.add(entry.name)
            data = tar.extractfile(entry).read()
            value = json.loads(data)
            if not re.fullmatch(r"[A-Za-z0-9.\-]{1,64}", value["id"]):
                raise ValueError(f"Invalid resource id in {entry.name}")
            check("member name", entry.name, f"package/ValueSet-{value['id']}.json")
            yield value, data
        check(f"{path} ValueSet count", len(seen), spec["count"])


def corpus(manifest, contract, cache, offline, emit):
    rows = {}
    identities = set()
    for key, spec in sorted(manifest["packages"].items()):
        if not re.fullmatch(r"[a-z0-9-]+", key):
            raise ValueError(f"Invalid package key {key}")
        for value, data in members(archive(cache, spec, offline), spec):
            row = describe(value)
            pair = row["canonical"], row["version"]
            if pair in identities:
                raise ValueError(f"Duplicate canonical and version {pair}")
            identities.add(pair)
            name = value["id"]
            relative = f"{key}/ValueSet-{name}.json"
            row.update(package=key, id=name, status=value["status"], sha256=sha(data),
                       path="value-sets/" + relative)
            emit(row["path"], data)
            if "expansion" in value:
                row["expansion_path"] = "expansions/" + relative
                emit(row["expansion_path"], encode(value["expansion"]))
            rows[key, name] = row

    counts = dict(resources=len(rows), canonicals=len({url for url, _ in identities}),
                  canonical_versions=len(identities))
    check("inventory", counts, manifest["counts"])
    cases = read(contract / "value-sets/cases.json")
    selected = set()
    for case in cases:
        key = case["package"], case["id"]
        if key in selected or key not in rows or not case["expect"]:
            raise ValueError(f"Invalid, duplicate or missing case {key}")
        selected.add(key)
        for field, expected in case["expect"].items():
            check(f"{key} {field}", rows[key][field], expected)
    if not selected:
        raise ValueError("No selected cases")
    emit("indexes/packages.json", encode(manifest))
    emit("indexes/value-sets.jsonl", b"".join(encode(rows[k]) for k in sorted(rows)))
    return dict(**counts, cases=len(selected), expansions=sum("expansion_path" in r for r in rows.values()))


def run(action, contract=CONTRACT, cache=CACHE, offline=False):
    result = {"synthetic": fixtures(contract)}
    if action == "fixtures":
        return result
    # One immutable tree per package manifest. A failed build never exposes a partial tree.
    manifest = read(contract / "packages.json")
    target = cache / "snapshots" / sha(encode(manifest))
    if action == "verify" or target.exists():
        if not target.is_dir():
            raise ValueError(f"Missing {target}. Run build first.")
        remaining = {p for p in target.rglob("*") if not p.is_dir()}

        def verify(name, data):
            path = target / name
            if path not in remaining or path.read_bytes() != data:
                raise ValueError(f"Missing or changed {path}")
            remaining.remove(path)

        result.update(corpus(manifest, contract, cache, offline or action == "verify", verify))
        if remaining:
            raise ValueError(f"Unexpected file {min(remaining)}")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as work:
            def write(name, data):
                path = Path(work) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)

            result.update(corpus(manifest, contract, cache, offline, write))
            Path(work).rename(target)
    return dict(result, snapshot=str(target))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("fixtures", "build", "verify"))
    parser.add_argument("--cache", type=Path, default=CACHE)
    parser.add_argument("--contract", type=Path, default=CONTRACT)
    parser.add_argument("--offline", action="store_true", help="Build only from verified cached packages")
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.action, args.contract, args.cache, args.offline), indent=2))
    except (ValueError, KeyError, OSError, tarfile.TarError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"FHIR corpus: {error}\n")
