#!/usr/bin/env python3
"""Import pinned public FHIR ValueSet packages into CEDAR Community Folders.

Creates (idempotently) a top-level ``FHIR`` Community Folder (shared read-only with Everybody,
opened, and flagged ``specialFolder = 'community'`` in Neo4j when local Neo4j is accessible),
creates one descriptive subfolder and matching child category under ``FHIR`` per pinned HL7
package in ``cedar-test-artifacts/contracts/fhir/packages.json``, and invokes
``FhirValueSetDirectoryImporter`` for each package in dependency order while excluding SNOMED CT,
CPT, and any unheld licensed terminologies.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

HOME = Path(os.environ.get("CEDAR_HOME", Path(__file__).resolve().parents[3]))
MANIFEST_DEFAULT = HOME / "cedar-test-artifacts/contracts/fhir/packages.json"
PACKAGES_DIR_DEFAULT = HOME / ".cedar/corpora/fhir/packages"


def default_jar(home: Path = HOME) -> Path:
    """Return the newest artifact library jar with dependencies, whatever its version."""
    target = home / "cedar-artifact-library/target"
    jars = list(target.glob("cedar-artifact-library-*-jar-with-dependencies.jar"))
    if jars:
        return max(jars, key=lambda p: p.stat().st_mtime)
    return target / "cedar-artifact-library-jar-with-dependencies.jar"


JAR_DEFAULT = default_jar()

DEFAULT_EXCLUDED_SYSTEMS: tuple[str, ...] = (
    "http://snomed.info/sct",
    "urn:oid:2.16.840.1.113883.6.96",
    "http://www.ama-assn.org/go/cpt",
    "urn:oid:2.16.840.1.113883.6.12",
)

# Import order: shared base terminologies and core specs first so dependent IGs resolve ValueSet refs.
IMPORT_ORDER: tuple[str, ...] = (
    "tho",
    "r4",
    "r5",
    "extensions",
    "uscore",
    "ips",
    "genomics",
    "mcode",
)

FHIR_ROOT_FOLDER_NAME = "FHIR"
FHIR_ROOT_FOLDER_DESCRIPTION = (
    "HL7 FHIR R4/R5 ValueSets imported into CEDAR as standalone reusable value constraints. "
    "Organized by source package with SNOMED CT and other unheld licensed terminologies excluded."
)
FHIR_ROOT_CATEGORY_NAME = "FHIR"
FHIR_ROOT_CATEGORY_IDENTIFIER = "fhir"
FHIR_ROOT_CATEGORY_DESCRIPTION = (
    "HL7 FHIR R4/R5 ValueSet definitions imported from public CC0 HL7 packages."
)

PACKAGE_METADATA: dict[str, dict[str, str]] = {
    "tho": {
        "folder": "HL7 Terminology (THO 7.5.0)",
        "summary": "Official HL7 v2, v3, and FHIR shared terminology value sets.",
        "license": "CC0-1.0",
    },
    "r4": {
        "folder": "FHIR R4 Core (4.0.1)",
        "summary": "Core HL7 FHIR Release 4 value sets.",
        "license": "CC0-1.0",
    },
    "r5": {
        "folder": "FHIR R5 Core (5.0.0)",
        "summary": "Core HL7 FHIR Release 5 value sets.",
        "license": "CC0-1.0",
    },
    "extensions": {
        "folder": "FHIR Extensions Pack (5.4.1)",
        "summary": "Cross-version HL7 FHIR extension value sets.",
        "license": "CC0-1.0",
    },
    "uscore": {
        "folder": "US Core (7.0.0)",
        "summary": "HL7 US Core / USCDI clinical implementation guide value sets.",
        "license": "CC0-1.0",
    },
    "ips": {
        "folder": "International Patient Summary (IPS 2.0.0)",
        "summary": "HL7 International Patient Summary cross-border clinical value sets.",
        "license": "CC0-1.0",
    },
    "genomics": {
        "folder": "Genomics Reporting (3.0.0)",
        "summary": "HL7 Clinical Genomics Reporting value sets (HPO, Sequence Ontology, LOINC, NCIt).",
        "license": "CC0-1.0",
    },
    "mcode": {
        "folder": "mCODE (4.0.0)",
        "summary": "HL7 Minimal Common Oncology Data Elements value sets (NCIt, ICD-10-CM, LOINC).",
        "license": "CC0-1.0",
    },
}


def folder_name_for(pkg_key: str, spec: dict[str, Any]) -> str:
    meta = PACKAGE_METADATA.get(pkg_key)
    if meta:
        return meta["folder"]
    return f"{spec['name']} ({spec['version']})"


def folder_description_for(pkg_key: str, spec: dict[str, Any]) -> str:
    meta = PACKAGE_METADATA.get(pkg_key, {})
    summary = meta.get("summary", f"FHIR ValueSet definitions from {spec['name']}.")
    lic = meta.get("license", "CC0-1.0")
    return (
        f"{spec['name']} {spec['version']} (FHIR {spec['fhirVersion']}, {lic}). "
        f"{summary} Source: {spec['url']}. "
        f"Excludes SNOMED CT, CPT, and other unheld licensed code systems."
    )


def ordered_package_keys(manifest: dict[str, Any], selected: list[str] | None = None) -> list[str]:
    available = set(manifest["packages"].keys())
    if selected:
        unknown = [k for k in selected if k not in available]
        if unknown:
            raise ValueError(f"Unknown package keys: {', '.join(unknown)}")
        chosen = set(selected)
    else:
        chosen = available
    ordered = [k for k in IMPORT_ORDER if k in chosen]
    for k in sorted(chosen):
        if k not in ordered:
            ordered.append(k)
    return ordered


def fhir_version_flag(spec: dict[str, Any]) -> str:
    ver = str(spec.get("fhirVersion", "4.0.1"))
    return "fhir-r5" if ver.startswith("5.") else "fhir-r4"


# Cloudflare in front of production refuses Python's default User-Agent.
USER_AGENT = "CEDAR-fhir-valueset-import/1"


class CedarRestClient:
    def __init__(
        self,
        resource_url: str,
        user_url: str,
        group_url: str,
        api_key: str,
        insecure: bool = False,
    ) -> None:
        self.resource_url = resource_url.rstrip("/")
        self.user_url = user_url.rstrip("/")
        self.group_url = group_url.rstrip("/")
        self.api_key = api_key
        self.ssl_ctx = ssl._create_unverified_context() if insecure else None

    def request(
        self,
        method: str,
        url: str,
        body: Any | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], Any]:
        hdrs = {
            "Authorization": f"apiKey {self.api_key}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        data: bytes | None = None
        if body is not None:
            hdrs["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=60) as resp:
                raw = resp.read().decode("utf-8")
                parsed = json.loads(raw) if raw.strip() else {}
                resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, resp_hdrs, parsed
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError:
                parsed = {"raw": raw}
            resp_hdrs = {k.lower(): v for k, v in e.headers.items()}
            return e.code, resp_hdrs, parsed

    def current_user(self) -> tuple[str, str]:
        """Return (user_id, home_folder_id) for the authenticated API key."""
        st, _, body = self.request("GET", f"{self.user_url}/users/current")
        if st == 200 and body.get("@id") and body.get("homeFolderId"):
            return body["@id"], body["homeFolderId"]
        uid = (body.get("parameters") or {}).get("currentUserId")
        if not uid:
            raise RuntimeError(f"Could not resolve current user via /users/current: HTTP {st} {body}")
        uuid = uid.rsplit("/", 1)[-1]
        st2, _, prof = self.request("GET", f"{self.user_url}/users/{urllib.parse.quote(uuid, safe='')}")
        if st2 != 200 or not prof.get("homeFolderId"):
            raise RuntimeError(f"GET /users/{uuid} failed: HTTP {st2} {prof}")
        return uid, prof["homeFolderId"]

    def everybody_group_id(self) -> str:
        st, _, body = self.request("GET", f"{self.group_url}/groups")
        if st != 200:
            raise RuntimeError(f"GET /groups failed: HTTP {st} {body}")
        groups = body.get("groups", body if isinstance(body, list) else [])
        for g in groups:
            if g.get("specialGroup") == "EVERYBODY":
                return g["@id"]
        raise RuntimeError("Could not find specialGroup == EVERYBODY in /groups")

    def find_special_folder(self, name: str) -> str | None:
        st, _, body = self.request(
            "GET", f"{self.resource_url}/search?mode=special-folders&resource_types=folder&limit=200"
        )
        if st != 200:
            return None
        for r in body.get("resources", []):
            if r.get("schema:name") == name:
                return r["@id"]
        return None

    def find_child_folder(self, parent_id: str, name: str) -> str | None:
        enc = urllib.parse.quote(parent_id, safe="")
        offset = 0
        limit = 200
        while True:
            st, _, body = self.request(
                "GET",
                f"{self.resource_url}/folders/{enc}/contents?resource_types=folder&limit={limit}&offset={offset}",
            )
            if st != 200:
                raise RuntimeError(f"GET /folders/{parent_id}/contents failed: HTTP {st} {body}")
            resources = body.get("resources", [])
            for r in resources:
                if r.get("schema:name") == name:
                    return r["@id"]
            if len(resources) < limit:
                return None
            offset += limit

    def ensure_folder(
        self,
        parent_id: str,
        name: str,
        description: str,
        owner_id: str,
        everybody_group_id: str,
        *,
        existing_id: str | None = None,
        create: bool = True,
    ) -> str | None:
        fid = existing_id or self.find_child_folder(parent_id, name)
        if fid is None:
            if not create:
                return None
            st, _, body = self.request(
                "POST",
                f"{self.resource_url}/folders",
                body={
                    "folderId": parent_id,
                    "schema:name": name,
                    "schema:description": description,
                },
            )
            if st != 201 or not body.get("@id"):
                raise RuntimeError(f"POST /folders ({name}) failed: HTTP {st} {body}")
            fid = body["@id"]
        if create:
            self.share_folder_with_everybody_and_open(fid, owner_id, everybody_group_id)
        return fid

    def share_folder_with_everybody_and_open(
        self, folder_id: str, owner_id: str, everybody_group_id: str
    ) -> None:
        enc = urllib.parse.quote(folder_id, safe="")
        # 1. Grant viewer role to Everybody (preserving existing grants if any).
        st_p, hdr_p, perms = self.request("GET", f"{self.resource_url}/folders/{enc}/permissions")
        if st_p == 200:
            group_perms = list(perms.get("groupPermissions") or [])
            has_everybody = any(
                (gp.get("group") or {}).get("@id") == everybody_group_id for gp in group_perms
            )
            if not has_everybody:
                group_perms.append({"group": {"@id": everybody_group_id}, "role": "viewer"})
                put_hdrs = {"If-Match": hdr_p["etag"]} if "etag" in hdr_p else {}
                st_put, _, err_put = self.request(
                    "PUT",
                    f"{self.resource_url}/folders/{enc}/permissions",
                    body={
                        "owner": {"@id": (perms.get("owner") or {}).get("@id", owner_id)},
                        "userPermissions": perms.get("userPermissions") or [],
                        "groupPermissions": group_perms,
                    },
                    headers=put_hdrs,
                )
                if st_put not in (200, 204):
                    raise RuntimeError(f"PUT /folders/{folder_id}/permissions failed: HTTP {st_put} {err_put}")

        # 2. Mark folder isOpen = true via JSON Merge Patch.
        st_g, hdr_g, folder_doc = self.request("GET", f"{self.resource_url}/folders/{enc}")
        if st_g == 200 and not folder_doc.get("isOpen"):
            patch_hdrs = {"Content-Type": "application/merge-patch+json"}
            if "etag" in hdr_g:
                patch_hdrs["If-Match"] = hdr_g["etag"]
            st_pat, _, err_pat = self.request(
                "PATCH",
                f"{self.resource_url}/folders/{enc}",
                body={"isOpen": True},
                headers=patch_hdrs,
            )
            if st_pat not in (200, 204):
                raise RuntimeError(f"PATCH /folders/{folder_id} isOpen failed: HTTP {st_pat} {err_pat}")

    def category_tree(self) -> dict[str, Any]:
        st, _, body = self.request("GET", f"{self.resource_url}/categories/tree")
        if st != 200 or not body.get("@id"):
            raise RuntimeError(f"GET /categories/tree failed: HTTP {st} {body}")
        return body

    def ensure_category(
        self,
        parent_node: dict[str, Any],
        name: str,
        description: str,
        identifier: str,
        *,
        create: bool = True,
    ) -> tuple[str | None, dict[str, Any] | None]:
        for child in parent_node.get("children") or []:
            if child.get("schema:name") == name or child.get("schema:identifier") == identifier:
                return child["@id"], child
        if not create:
            return None, None
        st, _, body = self.request(
            "POST",
            f"{self.resource_url}/categories",
            body={
                "schema:name": name,
                "schema:description": description,
                "parentCategoryId": parent_node["@id"],
                "schema:identifier": identifier,
            },
        )
        if st != 201 or not body.get("@id"):
            raise RuntimeError(f"POST /categories ({name}) failed: HTTP {st} {body}")
        node = {
            "@id": body["@id"],
            "schema:name": name,
            "schema:identifier": identifier,
            "children": [],
        }
        parent_node.setdefault("children", []).append(node)
        return body["@id"], node


def mark_community_folder_in_neo4j(
    folder_id: str, neo4j_http_url: str, user: str, password: str
) -> None:
    """Set ``specialFolder = 'community'`` on the folder node via Neo4j HTTP Transaction API."""
    endpoint = neo4j_http_url.rstrip("/") + "/db/neo4j/tx/commit"
    payload = {
        "statements": [
            {
                "statement": "MATCH (f:Folder {_id: $id}) SET f.specialFolder = 'community' RETURN f._id",
                "parameters": {"id": folder_id},
            }
        ]
    }
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Basic {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    errors = data.get("errors") or []
    if errors:
        raise RuntimeError(f"Neo4j Cypher error marking specialFolder: {errors}")
    results = data.get("results") or []
    rows = results[0].get("data", []) if results else []
    if len(rows) != 1:
        raise RuntimeError(f"Expected 1 folder updated in Neo4j for {folder_id}, got {len(rows)}")


def build_importer_command(
    *,
    jar: Path,
    mode: str,
    tgz_path: Path,
    work_dir: Path,
    fhir_ver: str,
    terminology_url: str,
    resource_url: str | None,
    folder_id: str | None,
    category_ids: list[str],
    refs_file: Path,
    excluded_systems: list[str],
    publish: bool,
    insecure: bool,
) -> list[str]:
    cmd = [
        "java",
        "-cp",
        str(jar),
        "org.metadatacenter.artifacts.model.valueconstraint.fhir.FhirValueSetDirectoryImporter",
        f"--{mode}",
        "--source",
        str(tgz_path),
        "--work-dir",
        str(work_dir),
        "--fhir-version",
        fhir_ver,
        "--strict-unheld-pins",
        "true",
        "--terminology-url",
        terminology_url,
        "--refs-file",
        str(refs_file),
    ]
    for sys_uri in excluded_systems:
        cmd.extend(["--exclude-system", sys_uri])
    if mode != "offline":
        assert resource_url and folder_id
        cmd.extend(["--resource-url", resource_url, "--folder-id", folder_id])
        for cid in category_ids:
            cmd.extend(["--category-id", cid])
        if publish:
            cmd.append("--publish")
    if insecure:
        cmd.append("--insecure")
    return cmd


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="Plan offline against terminology server only")
    mode.add_argument("--dry-run", action="store_true", help="Connected dry-run (no artifacts written)")
    mode.add_argument("--apply", action="store_true", help="Create folders/categories and import & publish")
    p.add_argument("--manifest", type=Path, default=MANIFEST_DEFAULT)
    p.add_argument("--packages-dir", type=Path, default=PACKAGES_DIR_DEFAULT)
    p.add_argument("--jar", type=Path, default=JAR_DEFAULT)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--packages", help="Comma-separated subset of package keys (default: all in manifest)")
    p.add_argument("--terminology-url", default="https://terminology.metadatacenter.orgx")
    p.add_argument("--resource-url", default="https://resource.metadatacenter.orgx")
    p.add_argument("--user-url", default="https://user.metadatacenter.orgx")
    p.add_argument("--group-url", default="https://group.metadatacenter.orgx")
    p.add_argument("--api-key", default=os.environ.get("CEDAR_API_KEY") or os.environ.get("CEDAR_ADMIN_USER_API_KEY"))
    p.add_argument("--neo4j-http-url", default="http://127.0.0.1:7474")
    p.add_argument("--neo4j-user", default=os.environ.get("CEDAR_NEO4J_USER_NAME", "neo4j"))
    p.add_argument("--neo4j-password", default=os.environ.get("CEDAR_NEO4J_USER_PASSWORD"))
    p.add_argument(
        "--parent-folder",
        help="Identifier of the folder to hold the FHIR folder (default: the key owner's home folder)",
    )
    p.add_argument("--skip-community-mark", action="store_true", help="Do not set specialFolder='community' in Neo4j")
    p.add_argument("--no-categories", action="store_true", help="Skip creating/attaching FHIR categories")
    p.add_argument("--no-publish", action="store_true", help="Leave imported value constraints as drafts")
    p.add_argument("--insecure", action="store_true", help="Disable TLS verification for local .orgx hosts")
    p.add_argument(
        "--exclude-system",
        action="append",
        dest="extra_excluded_systems",
        default=[],
        help="Additional code system URI to exclude (SNOMED CT and CPT are excluded by default)",
    )
    args = p.parse_args(argv)
    if not (args.offline or args.dry_run or args.apply):
        args.offline = True
    return args


def fhir_parent_folder(args: argparse.Namespace, home_folder_id: str) -> str:
    """Return the folder that holds the FHIR folder: --parent-folder if given, else the home folder."""
    return args.parent_folder or home_folder_id


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    mode = "apply" if args.apply else ("dry-run" if args.dry_run else "offline")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    selected = [s.strip() for s in args.packages.split(",") if s.strip()] if args.packages else None
    pkg_keys = ordered_package_keys(manifest, selected)

    excluded_systems = list(dict.fromkeys([*DEFAULT_EXCLUDED_SYSTEMS, *args.extra_excluded_systems]))
    if not args.jar.is_file():
        raise FileNotFoundError(
            f"Missing artifact library jar: {args.jar}. Run ./mvnw package -DskipTests in "
            "cedar-artifact-library, or pass --jar."
        )
    args.work_dir.mkdir(parents=True, exist_ok=True)
    refs_file = args.work_dir / "published-refs.json"

    # Verify all required package archives exist locally.
    pkg_paths: dict[str, Path] = {}
    for key in pkg_keys:
        spec = manifest["packages"][key]
        tgz = args.packages_dir / f"{spec['sha256']}.tgz"
        if not tgz.is_file():
            raise FileNotFoundError(
                f"Missing cached package archive for '{key}': {tgz}. Run fhir_corpus.py build first."
            )
        pkg_paths[key] = tgz

    fhir_folder_id: str | None = None
    pkg_folder_ids: dict[str, str | None] = {k: None for k in pkg_keys}
    fhir_cat_id: str | None = None
    pkg_cat_ids: dict[str, str | None] = {k: None for k in pkg_keys}

    if mode != "offline":
        if not args.api_key:
            raise ValueError("--api-key (or CEDAR_API_KEY / CEDAR_ADMIN_USER_API_KEY) is required.")
        client = CedarRestClient(
            args.resource_url, args.user_url, args.group_url, args.api_key, insecure=args.insecure
        )
        owner_id, home_folder_id = client.current_user()
        everybody_id = client.everybody_group_id()
        create = mode == "apply"

        existing_fhir = client.find_special_folder(FHIR_ROOT_FOLDER_NAME)
        fhir_folder_id = client.ensure_folder(
            fhir_parent_folder(args, home_folder_id),
            FHIR_ROOT_FOLDER_NAME,
            FHIR_ROOT_FOLDER_DESCRIPTION,
            owner_id,
            everybody_id,
            existing_id=existing_fhir,
            create=create,
        )
        if create and fhir_folder_id and not args.skip_community_mark:
            if not args.neo4j_password:
                raise ValueError(
                    "Neo4j password (--neo4j-password or CEDAR_NEO4J_USER_PASSWORD) is required to mark "
                    "the FHIR folder as a Community Folder (or pass --skip-community-mark)."
                )
            mark_community_folder_in_neo4j(
                fhir_folder_id, args.neo4j_http_url, args.neo4j_user, args.neo4j_password
            )
            print(f"[setup] Marked FHIR Community Folder in Neo4j: {fhir_folder_id}")

        if fhir_folder_id:
            for key in pkg_keys:
                spec = manifest["packages"][key]
                pkg_folder_ids[key] = client.ensure_folder(
                    fhir_folder_id,
                    folder_name_for(key, spec),
                    folder_description_for(key, spec),
                    owner_id,
                    everybody_id,
                    create=create,
                )

        if not args.no_categories:
            root_cat = client.category_tree()
            fhir_cat_id, fhir_cat_node = client.ensure_category(
                root_cat,
                FHIR_ROOT_CATEGORY_NAME,
                FHIR_ROOT_CATEGORY_DESCRIPTION,
                FHIR_ROOT_CATEGORY_IDENTIFIER,
                create=create,
            )
            if fhir_cat_node is not None:
                for key in pkg_keys:
                    spec = manifest["packages"][key]
                    cid, _ = client.ensure_category(
                        fhir_cat_node,
                        folder_name_for(key, spec),
                        folder_description_for(key, spec),
                        f"fhir:{key}",
                        create=create,
                    )
                    pkg_cat_ids[key] = cid

    overall: dict[str, Any] = {
        "mode": mode,
        "fhirFolderId": fhir_folder_id,
        "fhirCategoryId": fhir_cat_id,
        "excludedSystems": excluded_systems,
        "packages": {},
        "totals": {
            "totalScanned": 0,
            "eligible": 0,
            "createCount": 0,
            "skipExistingCount": 0,
            "excludedCount": 0,
            "unsupportedCount": 0,
            "createdCount": 0,
            "publishedCount": 0,
            "categoryAttachmentsCount": 0,
            "applyErrorCount": 0,
        },
    }

    env = os.environ.copy()
    if args.api_key:
        env["CEDAR_API_KEY"] = args.api_key

    for key in pkg_keys:
        spec = manifest["packages"][key]
        pkg_work = args.work_dir / key
        effective_mode = mode
        folder_id = pkg_folder_ids[key]
        if mode == "dry-run" and folder_id is None:
            # Target subfolder does not exist yet on server; fall back to offline plan for this package.
            effective_mode = "offline"
        cat_ids = [c for c in (fhir_cat_id, pkg_cat_ids[key]) if c]
        cmd = build_importer_command(
            jar=args.jar,
            mode=effective_mode,
            tgz_path=pkg_paths[key],
            work_dir=pkg_work,
            fhir_ver=fhir_version_flag(spec),
            terminology_url=args.terminology_url,
            resource_url=args.resource_url,
            folder_id=folder_id,
            category_ids=cat_ids,
            refs_file=refs_file,
            excluded_systems=excluded_systems,
            publish=not args.no_publish,
            insecure=args.insecure,
        )
        print(f"\n=== [{key}] {folder_name_for(key, spec)} ({effective_mode}) ===", flush=True)
        proc = subprocess.run(cmd, env=env)
        sum_file = pkg_work / "summary.json"
        if not sum_file.is_file():
            raise RuntimeError(f"Importer did not produce {sum_file} (exit={proc.returncode})")
        pkg_sum = json.loads(sum_file.read_text(encoding="utf-8"))
        overall["packages"][key] = {
            "folderName": folder_name_for(key, spec),
            "folderId": folder_id,
            "categoryId": pkg_cat_ids[key],
            "exitCode": proc.returncode,
            **pkg_sum,
        }
        for k in overall["totals"]:
            overall["totals"][k] += int(pkg_sum.get(k, 0))

    summary_out = args.work_dir / "overall-summary.json"
    summary_out.write_text(json.dumps(overall, indent=2) + "\n", encoding="utf-8")
    print("\n=== OVERALL SUMMARY ===", flush=True)
    print(json.dumps(overall["totals"], indent=2), flush=True)
    return 1 if overall["totals"]["applyErrorCount"] > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
