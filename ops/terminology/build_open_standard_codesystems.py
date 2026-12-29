#!/usr/bin/env python3
"""Build FHIR CodeSystem JSON snapshots for open standard external code systems.

Fetches open authoritative releases for the curated ``sourceSystem = "external"``
code systems declared in ``cedar-terminology-server``'s ``registry.json``:

- ``UCUM``    (``http://unitsofmeasure.org``) — UCUM essence XML + NLM Clinical Tables common units
- ``BCP47``   (``urn:ietf:bcp:47``) — IANA Language Subtag Registry
- ``BCP13``   (``urn:ietf:bcp:13``) — IANA Media Types CSV registries
- ``ISO3166`` (``urn:iso:std:iso:3166``) — ISO 3166-1 alpha-2, alpha-3, and numeric codes
- ``ISO4217`` (``urn:iso:std:iso:4217``) — SIX / ISO 4217 currency codes XML
- ``CVX``     (``http://hl7.org/fhir/sid/cvx``) — CDC NCIRD CVX vaccine codes
- ``NUCC``    (``http://nucc.org/provider-taxonomy``) — NUCC Health Care Provider Taxonomy CSV (hierarchical)

For compositional/open-ended standards (``UCUM``, ``BCP47``, ``BCP13``), passing
``--augment-from-fhir-packages <dir>`` additionally merges compound/regional expressions
explicitly enumerated in cached CC0 HL7 FHIR packages (e.g. ``ValueSet-ucum-common``
and ``ValueSet-languages``) without replacing authoritative displays.

Optionally invokes ``org.metadatacenter.terms.ingest.IngestJob --source fhir-codesystem
--source-system external --set-latest`` to ingest all generated files into the local
CEDAR terminology catalog.
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

USER_AGENT = "CEDAR-terminology-open-standards/1.0"

UCUM_ESSENCE_URL = "https://raw.githubusercontent.com/ucum-org/ucum/main/ucum-essence.xml"
NLM_UCUM_API_BASE = (
    "https://clinicaltables.nlm.nih.gov/api/ucum/v3/search"
    "?terms=&maxList=500&ef=cs_code,name,category"
)
IANA_BCP47_URL = "https://www.iana.org/assignments/language-subtag-registry/language-subtag-registry"
IANA_BCP13_TYPES = (
    "application",
    "audio",
    "font",
    "haptics",
    "image",
    "message",
    "model",
    "multipart",
    "text",
    "video",
)
IANA_BCP13_URL_TEMPLATE = "https://www.iana.org/assignments/media-types/{media_type}.csv"
ISO3166_URL = "https://salsa.debian.org/iso-codes-team/iso-codes/-/raw/main/data/iso_3166-1.json"
ISO4217_URL = (
    "https://www.six-group.com/dam/download/financial-information/data-center/"
    "iso-currrency/lists/list-one.xml"
)
CDC_CVX_URL = "https://www2a.cdc.gov/vaccines/iis/iisstandards/downloads/cvx.txt"
NUCC_CSV_URL = "https://www.nucc.org/images/stories/CSV/nucc_taxonomy_261.csv"
NUCC_VERSION = "26.1"

ALL_SYSTEMS = ("UCUM", "BCP47", "BCP13", "ISO3166", "ISO4217", "CVX", "NUCC")


def fetch_text(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def collect_fhir_package_codes(packages_dir: Path | None, target_systems: set[str]) -> dict[str, dict[str, str]]:
    """Scan cached FHIR .tgz packages for explicit ValueSet concept enumerations."""
    found: dict[str, dict[str, str]] = {s: {} for s in target_systems}
    if packages_dir is None or not packages_dir.is_dir():
        return found
    for tgz in sorted(packages_dir.glob("*.tgz")):
        with tarfile.open(tgz, "r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                name = member.name.lstrip("./")
                if not (name.startswith("package/ValueSet-") and name.endswith(".json") and name.count("/") == 1):
                    continue
                extracted = tf.extractfile(member)
                if extracted is None:
                    continue
                try:
                    vs = json.load(extracted)
                except json.JSONDecodeError:
                    continue
                if vs.get("resourceType") != "ValueSet":
                    continue
                comp = vs.get("compose") or {}
                for block in (comp.get("include") or []) + (comp.get("exclude") or []):
                    sys_uri = str(block.get("system") or "").split("|", 1)[0].strip()
                    if sys_uri not in found:
                        continue
                    bucket = found[sys_uri]
                    for c in block.get("concept") or []:
                        code = str(c.get("code") or "").strip()
                        if not code:
                            continue
                        display = str(c.get("display") or "").strip()
                        if code not in bucket or (not bucket[code] and display):
                            bucket[code] = display
    return found


def parse_ucum_essence(xml_text: str) -> tuple[str, str | None, dict[str, dict[str, Any]]]:
    root = ET.fromstring(xml_text)
    version = root.attrib.get("version") or "2.1"
    rev_date = root.attrib.get("revision-date")
    concepts: dict[str, dict[str, Any]] = {}
    for elem in root:
        tag = elem.tag.split("}")[-1]
        if tag not in ("base-unit", "unit"):
            continue
        code = (elem.attrib.get("Code") or "").strip()
        if not code:
            continue
        names = [
            (child.text or "").strip()
            for child in elem
            if child.tag.split("}")[-1] == "name" and (child.text or "").strip()
        ]
        display = names[0] if names else code
        entry: dict[str, Any] = {"code": code, "display": display}
        if len(names) > 1:
            entry["designation"] = [{"value": alt} for alt in names[1:]]
        concepts[code] = entry
    return version, rev_date, concepts


def parse_nlm_ucum_pages(pages: list[list[Any]]) -> dict[str, dict[str, Any]]:
    concepts: dict[str, dict[str, Any]] = {}
    for page in pages:
        if len(page) < 3 or not isinstance(page[1], list) or not isinstance(page[2], dict):
            continue
        codes = page[1]
        extra = page[2]
        names = extra.get("name") or []
        categories = extra.get("category") or []
        for i, raw_code in enumerate(codes):
            code = str(raw_code or "").strip()
            if not code:
                continue
            name = str(names[i]).strip() if i < len(names) and names[i] else code
            entry: dict[str, Any] = {"code": code, "display": name}
            if i < len(categories) and categories[i]:
                entry["definition"] = f"UCUM common unit ({str(categories[i]).strip()})"
            concepts.setdefault(code, entry)
    return concepts


def fetch_nlm_ucum_pages() -> list[list[Any]]:
    pages: list[list[Any]] = []
    offset = 0
    while True:
        raw = fetch_text(f"{NLM_UCUM_API_BASE}&offset={offset}")
        data = json.loads(raw)
        pages.append(data)
        total = int(data[0]) if data and isinstance(data[0], int) else 0
        returned = len(data[1]) if len(data) > 1 and isinstance(data[1], list) else 0
        offset += returned
        if returned == 0 or offset >= total:
            break
    return pages


def build_ucum_codesystem(
    essence_xml: str,
    nlm_pages: list[list[Any]],
    extra_codes: dict[str, str] | None = None,
) -> dict[str, Any]:
    version, rev_date, concepts = parse_ucum_essence(essence_xml)
    for code, entry in parse_nlm_ucum_pages(nlm_pages).items():
        concepts.setdefault(code, entry)
    for code, display in (extra_codes or {}).items():
        concepts.setdefault(code, {"code": code, "display": display or code})
    ordered = [concepts[k] for k in sorted(concepts)]
    return {
        "resourceType": "CodeSystem",
        "id": "ucum",
        "url": "http://unitsofmeasure.org",
        "version": version,
        "name": "UCUM",
        "title": "Unified Code for Units of Measure (UCUM)",
        "status": "active",
        "date": rev_date or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "publisher": "Regenstrief Institute",
        "content": "complete",
        "caseSensitive": True,
        "count": len(ordered),
        "concept": ordered,
    }


def parse_bcp47_registry(registry_text: str) -> tuple[str | None, dict[str, dict[str, Any]]]:
    file_date: str | None = None
    concepts: dict[str, dict[str, Any]] = {}
    for stanza in registry_text.split("%%"):
        lines = stanza.splitlines()
        fields: dict[str, list[str]] = {}
        current_key: str | None = None
        for line in lines:
            if not line.strip():
                continue
            if line.startswith(" ") and current_key is not None:
                fields[current_key][-1] += " " + line.strip()
            elif ":" in line:
                k, v = line.split(":", 1)
                current_key = k.strip()
                fields.setdefault(current_key, []).append(v.strip())
        if "File-Date" in fields:
            file_date = fields["File-Date"][0]
            continue
        rec_type = (fields.get("Type") or [""])[0]
        if rec_type not in ("language", "grandfathered", "redundant"):
            continue
        code = (fields.get("Subtag") or fields.get("Tag") or [""])[0].strip()
        if not code:
            continue
        descs = fields.get("Description") or [code]
        entry: dict[str, Any] = {"code": code, "display": descs[0]}
        if len(descs) > 1:
            entry["designation"] = [{"value": d} for d in descs[1:]]
        if "Deprecated" in fields:
            entry["property"] = [{"code": "status", "valueCode": "deprecated"}]
        concepts[code] = entry
    return file_date, concepts


def build_bcp47_codesystem(
    registry_text: str, extra_codes: dict[str, str] | None = None
) -> dict[str, Any]:
    file_date, concepts = parse_bcp47_registry(registry_text)
    for code, display in (extra_codes or {}).items():
        concepts.setdefault(code, {"code": code, "display": display or code})
    ordered = [concepts[k] for k in sorted(concepts)]
    return {
        "resourceType": "CodeSystem",
        "id": "bcp47",
        "url": "urn:ietf:bcp:47",
        "version": file_date or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "name": "BCP47",
        "title": "IETF BCP-47 Language Tags",
        "status": "active",
        "date": file_date or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "publisher": "IETF / IANA",
        "content": "complete",
        "caseSensitive": False,
        "count": len(ordered),
        "concept": ordered,
    }


def parse_bcp13_csvs(csv_by_type: dict[str, str]) -> dict[str, dict[str, Any]]:
    concepts: dict[str, dict[str, Any]] = {}
    for media_type, text in csv_by_type.items():
        reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
        for row in reader:
            raw_name = (row.get("Name") or "").strip()
            template = (row.get("Template") or "").strip()
            if template and "/" in template and " " not in template:
                code = template
            elif raw_name:
                base = raw_name.split(" ", 1)[0].strip()
                if not base:
                    continue
                code = f"{media_type}/{base}"
            else:
                continue
            entry: dict[str, Any] = {"code": code, "display": code}
            upper_name = raw_name.upper()
            if "OBSOLETE" in upper_name or "DEPRECATED" in upper_name:
                entry["property"] = [{"code": "status", "valueCode": "deprecated"}]
            concepts.setdefault(code, entry)
    return concepts


def build_bcp13_codesystem(
    csv_by_type: dict[str, str], extra_codes: dict[str, str] | None = None
) -> dict[str, Any]:
    concepts = parse_bcp13_csvs(csv_by_type)
    for code, display in (extra_codes or {}).items():
        concepts.setdefault(code, {"code": code, "display": display or code})
    ordered = [concepts[k] for k in sorted(concepts)]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return {
        "resourceType": "CodeSystem",
        "id": "bcp13",
        "url": "urn:ietf:bcp:13",
        "version": today,
        "name": "BCP13",
        "title": "IETF BCP-13 MIME Types",
        "status": "active",
        "date": today,
        "publisher": "IETF / IANA",
        "content": "complete",
        "caseSensitive": False,
        "count": len(ordered),
        "concept": ordered,
    }


def build_iso3166_codesystem(iso_json_text: str) -> dict[str, Any]:
    data = json.loads(iso_json_text)
    concepts: dict[str, dict[str, Any]] = {}
    for row in data.get("3166-1") or []:
        name = str(row.get("name") or "").strip()
        official = str(row.get("official_name") or "").strip()
        for field in ("alpha_2", "alpha_3", "numeric"):
            code = str(row.get(field) or "").strip()
            if not code:
                continue
            entry: dict[str, Any] = {"code": code, "display": name or code}
            if official and official != name:
                entry["definition"] = official
            concepts.setdefault(code, entry)
    ordered = [concepts[k] for k in sorted(concepts)]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return {
        "resourceType": "CodeSystem",
        "id": "iso3166",
        "url": "urn:iso:std:iso:3166",
        "version": today,
        "name": "ISO3166",
        "title": "ISO 3166-1 Country Codes",
        "status": "active",
        "date": today,
        "publisher": "ISO",
        "content": "complete",
        "caseSensitive": True,
        "count": len(ordered),
        "concept": ordered,
    }


def build_iso4217_codesystem(xml_text: str) -> dict[str, Any]:
    root = ET.fromstring(xml_text)
    published = root.attrib.get("Pblshd") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    concepts: dict[str, dict[str, Any]] = {}
    for ntry in root.findall(".//CcyNtry"):
        code_el = ntry.find("Ccy")
        name_el = ntry.find("CcyNm")
        if code_el is None or not (code_el.text or "").strip():
            continue
        code = code_el.text.strip()
        display = (name_el.text or "").strip() if name_el is not None else code
        concepts.setdefault(code, {"code": code, "display": display or code})
    ordered = [concepts[k] for k in sorted(concepts)]
    return {
        "resourceType": "CodeSystem",
        "id": "iso4217",
        "url": "urn:iso:std:iso:4217",
        "version": published,
        "name": "ISO4217",
        "title": "ISO 4217 Currency Codes",
        "status": "active",
        "date": published,
        "publisher": "ISO / SIX",
        "content": "complete",
        "caseSensitive": True,
        "count": len(ordered),
        "concept": ordered,
    }


def build_cvx_codesystem(cvx_text: str) -> dict[str, Any]:
    concepts: dict[str, dict[str, Any]] = {}
    latest_date: str | None = None
    for line in cvx_text.lstrip("\ufeff").splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 5:
            continue
        code = parts[0]
        if not code:
            continue
        short_desc = parts[1] or parts[2] or code
        full_name = parts[2]
        status = parts[4]
        updated = parts[6] if len(parts) > 6 else ""
        if updated and len(updated) == 10 and "/" in updated:
            iso_d = updated.replace("/", "-")
            if latest_date is None or iso_d > latest_date:
                latest_date = iso_d
        entry: dict[str, Any] = {"code": code, "display": short_desc}
        if full_name and full_name != short_desc:
            entry["definition"] = full_name
        if status.lower() == "inactive":
            entry["property"] = [{"code": "status", "valueCode": "inactive"}]
        concepts[code] = entry
    ordered = [concepts[k] for k in sorted(concepts)]
    date_str = latest_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return {
        "resourceType": "CodeSystem",
        "id": "cvx",
        "url": "http://hl7.org/fhir/sid/cvx",
        "version": date_str,
        "name": "CVX",
        "title": "Vaccine Administered (CVX)",
        "status": "active",
        "date": date_str,
        "publisher": "CDC NCIRD",
        "content": "complete",
        "caseSensitive": True,
        "count": len(ordered),
        "concept": ordered,
    }


def build_nucc_codesystem(nucc_csv_text: str, version: str = NUCC_VERSION) -> dict[str, Any]:
    reader = csv.DictReader(io.StringIO(nucc_csv_text.lstrip("\ufeff")))
    rows = [r for r in reader if (r.get("Code") or "").strip()]
    # Build 2-level hierarchy: Classification (Specialization == "") -> Specialization children.
    class_nodes: dict[tuple[str, str], dict[str, Any]] = {}
    top_level: list[dict[str, Any]] = []
    specializations: list[tuple[tuple[str, str], dict[str, Any]]] = []

    def make_node(r: dict[str, str]) -> dict[str, Any]:
        code = r["Code"].strip()
        display = (r.get("Display Name") or r.get("Specialization") or r.get("Classification") or code).strip()
        node: dict[str, Any] = {"code": code, "display": display}
        defn = (r.get("Definition") or "").strip()
        if defn:
            node["definition"] = defn
        return node

    for r in rows:
        grouping = (r.get("Grouping") or "").strip()
        classification = (r.get("Classification") or "").strip()
        spec = (r.get("Specialization") or "").strip()
        node = make_node(r)
        if not spec:
            class_nodes[(grouping, classification)] = node
            top_level.append(node)
        else:
            specializations.append(((grouping, classification), node))

    for parent_key, child in specializations:
        parent = class_nodes.get(parent_key)
        if parent is not None and parent["code"] != child["code"]:
            parent.setdefault("concept", []).append(child)
        else:
            top_level.append(child)

    def sort_tree(nodes: list[dict[str, Any]]) -> None:
        nodes.sort(key=lambda n: n["code"])
        for n in nodes:
            if "concept" in n:
                sort_tree(n["concept"])

    sort_tree(top_level)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return {
        "resourceType": "CodeSystem",
        "id": "nucc",
        "url": "http://nucc.org/provider-taxonomy",
        "version": version,
        "name": "NUCC",
        "title": "NUCC Health Care Provider Taxonomy",
        "status": "active",
        "date": today,
        "publisher": "National Uniform Claim Committee",
        "hierarchyMeaning": "is-a",
        "content": "complete",
        "caseSensitive": True,
        "count": len(rows),
        "concept": top_level,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--output-dir",
        type=Path,
        default=Path.home() / "CEDAR/.cedar/corpora/fhir/external-codesystems",
        help="Directory to write generated FHIR CodeSystem JSON files and manifest.json.",
    )
    p.add_argument(
        "--systems",
        default=",".join(ALL_SYSTEMS),
        help="Comma-separated subset of systems to build (default: all 7).",
    )
    p.add_argument(
        "--augment-from-fhir-packages",
        type=Path,
        default=None,
        help="Optional directory of cached CC0 HL7 FHIR .tgz packages used to augment compositional codes (UCUM/BCP47/BCP13).",
    )
    p.add_argument(
        "--ingest",
        action="store_true",
        help="Invoke IngestJob --source fhir-codesystem --source-system external --set-latest after building.",
    )
    p.add_argument("--catalog", type=Path, default=None, help="Path to catalog.sqlite (required with --ingest).")
    p.add_argument("--snapshots-dir", type=Path, default=None, help="Path to snapshots directory (required with --ingest).")
    p.add_argument(
        "--ingest-classpath",
        default=None,
        help="Java classpath for IngestJob (required with --ingest).",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    selected = [s.strip().upper() for s in args.systems.split(",") if s.strip()]
    unknown = [s for s in selected if s not in ALL_SYSTEMS]
    if unknown:
        print(f"Unknown system(s): {', '.join(unknown)}. Expected subset of {', '.join(ALL_SYSTEMS)}", file=sys.stderr)
        return 2

    args.output_dir.mkdir(parents=True, exist_ok=True)
    extra_by_uri = collect_fhir_package_codes(
        args.augment_from_fhir_packages,
        {"http://unitsofmeasure.org", "urn:ietf:bcp:47", "urn:ietf:bcp:13"},
    )

    built_files: list[Path] = []
    manifest: dict[str, Any] = {"generatedAt": datetime.now(timezone.utc).isoformat(), "systems": {}}

    for sys_name in selected:
        print(f"[build] Fetching & building external:{sys_name} ...", flush=True)
        if sys_name == "UCUM":
            cs = build_ucum_codesystem(
                fetch_text(UCUM_ESSENCE_URL),
                fetch_nlm_ucum_pages(),
                extra_by_uri["http://unitsofmeasure.org"],
            )
        elif sys_name == "BCP47":
            cs = build_bcp47_codesystem(fetch_text(IANA_BCP47_URL), extra_by_uri["urn:ietf:bcp:47"])
        elif sys_name == "BCP13":
            csvs = {mt: fetch_text(IANA_BCP13_URL_TEMPLATE.format(media_type=mt)) for mt in IANA_BCP13_TYPES}
            cs = build_bcp13_codesystem(csvs, extra_by_uri["urn:ietf:bcp:13"])
        elif sys_name == "ISO3166":
            cs = build_iso3166_codesystem(fetch_text(ISO3166_URL))
        elif sys_name == "ISO4217":
            cs = build_iso4217_codesystem(fetch_text(ISO4217_URL))
        elif sys_name == "CVX":
            cs = build_cvx_codesystem(fetch_text(CDC_CVX_URL))
        elif sys_name == "NUCC":
            cs = build_nucc_codesystem(fetch_text(NUCC_CSV_URL))
        else:
            continue

        out_path = args.output_dir / f"{sys_name}.json"
        payload = (json.dumps(cs, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        out_path.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        manifest["systems"][sys_name] = {
            "url": cs["url"],
            "version": cs["version"],
            "count": cs["count"],
            "sha256": digest,
            "file": out_path.name,
        }
        built_files.append(out_path)
        print(f"  -> {out_path.name}: {cs['count']} concepts (version={cs['version']}, sha256={digest[:12]})", flush=True)

    (args.output_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    if args.ingest:
        if not args.catalog or not args.snapshots_dir or not args.ingest_classpath:
            print("--ingest requires --catalog, --snapshots-dir, and --ingest-classpath", file=sys.stderr)
            return 2
        cmd = [
            "java",
            "-cp",
            args.ingest_classpath,
            "org.metadatacenter.terms.ingest.IngestJob",
            str(args.catalog),
            str(args.snapshots_dir),
            "--source",
            "fhir-codesystem",
            "--source-system",
            "external",
            "--set-latest",
        ]
        for f in built_files:
            cmd.extend(["--file", str(f)])
        print(f"[ingest] Running IngestJob for {len(built_files)} external CodeSystems ...", flush=True)
        proc = subprocess.run(cmd, check=False)
        return proc.returncode

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
