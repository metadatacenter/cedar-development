#!/usr/bin/env python3
"""Cross-tenant BOLA/IDOR and anonymous authorization replay harness for CEDAR microservices.

Mints disposable, private resources owned by User 1 (never shared, never opened), collects their
current ETags so conditional write checks do not mask missing authorization, then replays every
object-addressed and privileged route across the CEDAR backend as:

  - User 2 (a separate non-admin tenant with zero grants on User 1's resources)
  - Anonymous (no Authorization header)
  - Direct artifact-server caller without the internal service key (boundary check)

Any 2xx response to an unauthorized caller is reported as a BOLA/IDOR finding; any 5xx response is
reported as a server error; unexpected 4xx responses (such as 400/422/428) are reported as warnings
or failures so probe payloads and authz-before-validation ordering can be verified.

All minted disposable resources are deleted in a finally block.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import ssl
import sys
from typing import Any, Optional
import urllib.error
import urllib.parse
import urllib.request
import uuid


DEFAULT_HOST = "metadatacenter.orgx"

SERVICE_PORTS: dict[str, tuple[int, str, bool]] = {
    # service: (default_port, env_var, uses_https_vhost_by_default)
    "resource": (9007, "CEDAR_RESOURCE_BASE", True),
    "user": (9005, "CEDAR_USER_BASE", True),
    "group": (9009, "CEDAR_GROUP_BASE", True),
    "messaging": (9012, "CEDAR_MESSAGING_BASE", True),
    "monitor": (9014, "CEDAR_MONITOR_BASE", True),
    "bridge": (9015, "CEDAR_BRIDGE_BASE", True),
    "terminology": (9004, "CEDAR_TERMINOLOGY_BASE", True),
    "repo": (9002, "CEDAR_REPO_BASE", True),
    "openview": (9013, "CEDAR_OPENVIEW_BASE", False),
    "worker": (9011, "CEDAR_WORKER_BASE", False),
    "artifact": (9001, "CEDAR_ARTIFACT_BASE", False),
}


@dataclass(frozen=True)
class Probe:
    id: str
    service: str
    method: str
    path: str
    actor: str  # "user2", "anonymous", "user1-no-service-key", "user2-no-service-key"
    expected_statuses: tuple[int, ...] = (401, 403, 404)
    body: Optional[Any] = None
    content_type: Optional[str] = None
    if_match: Optional[str] = None
    note: str = ""


@dataclass
class ProbeResult:
    id: str
    service: str
    method: str
    path: str
    actor: str
    expected_statuses: list[int]
    actual_status: Optional[int]
    outcome: str  # "pass", "bola", "server_error", "unexpected_status", "network_error"
    detail: str = ""
    note: str = ""


@dataclass
class MintedResources:
    run_id: str
    user1_id: str
    user1_uuid: str
    user1_home_folder_id: str
    user2_id: str
    user2_uuid: str
    user2_home_folder_id: str
    folder_id: str = ""
    folder_etag: str = ""
    field_id: str = ""
    field_etag: str = ""
    field_body: dict[str, Any] = field(default_factory=dict)
    element_id: str = ""
    element_etag: str = ""
    element_body: dict[str, Any] = field(default_factory=dict)
    template_id: str = ""
    template_etag: str = ""
    template_body: dict[str, Any] = field(default_factory=dict)
    instance_id: str = ""
    instance_etag: str = ""
    instance_body: dict[str, Any] = field(default_factory=dict)
    value_constraint_id: str = ""
    value_constraint_etag: str = ""
    value_constraint_body: dict[str, Any] = field(default_factory=dict)
    group_id: str = ""
    group_etag: str = ""
    group_users_etag: str = ""
    api_key_id: str = ""
    message_id: str = ""
    message_etag: str = ""
    root_category_id: str = ""
    root_category_etag: str = ""
    user1_etag: str = ""


def resolve_service_bases(host: str, env: dict[str, str], use_http_local: bool = False) -> dict[str, str]:
    bases: dict[str, str] = {}
    for svc, (port, env_var, uses_vhost) in SERVICE_PORTS.items():
        if env.get(env_var):
            bases[svc] = env[env_var].rstrip("/")
        elif uses_vhost and not use_http_local:
            bases[svc] = f"https://{svc}.{host}"
        else:
            bases[svc] = f"http://127.0.0.1:{port}"
    return bases


def enc(value: str) -> str:
    return urllib.parse.quote(value, safe="")


class HttpClient:
    def __init__(self, insecure_tls: bool = False, timeout: float = 30.0) -> None:
        self.timeout = timeout
        if insecure_tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            self.ssl_context: Optional[ssl.SSLContext] = ctx
        else:
            self.ssl_context = None

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        body: Optional[Any] = None,
        content_type: Optional[str] = None,
    ) -> tuple[int, dict[str, str], str]:
        req_headers = dict(headers or {})
        data: Optional[bytes] = None
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                data = bytes(body)
            elif isinstance(body, str):
                data = body.encode("utf-8")
            else:
                data = json.dumps(body).encode("utf-8")
            if content_type:
                req_headers["Content-Type"] = content_type
            elif "Content-Type" not in req_headers:
                req_headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ssl_context) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                text = resp.read().decode("utf-8", errors="replace")
                return resp.status, resp_headers, text
        except urllib.error.HTTPError as exc:
            resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
            text = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            return exc.code, resp_headers, text


def keycloak_token(
    client: HttpClient,
    keycloak_base: str,
    realm: str,
    username: str,
    password: str,
    client_id: str = "cedar-e2e",
) -> tuple[str, str]:
    url = f"{keycloak_base.rstrip('/')}/realms/{realm}/protocol/openid-connect/token"
    form = urllib.parse.urlencode(
        {
            "grant_type": "password",
            "client_id": client_id,
            "username": username,
            "password": password,
        }
    )
    status, _headers, text = client.request(
        "POST",
        url,
        body=form,
        content_type="application/x-www-form-urlencoded",
    )
    if status != 200:
        raise RuntimeError(f"Keycloak token request failed for {username}: HTTP {status}")
    tok = json.loads(text)["access_token"]
    payload_b64 = tok.split(".")[1]
    payload_b64 += "=" * (-len(payload_b64) % 4)
    sub = json.loads(base64.urlsafe_b64decode(payload_b64))["sub"]
    return tok, sub


def fetch_user_profile(client: HttpClient, user_base: str, token: str, sub: str) -> tuple[dict[str, Any], str]:
    status, headers, text = client.request(
        "GET",
        f"{user_base}/users/{enc(sub)}",
        headers={"Authorization": f"Bearer {token}"},
    )
    if status != 200:
        raise RuntimeError(f"Failed to read user profile for {sub}: HTTP {status}: {text[:200]}")
    return json.loads(text), headers.get("etag", "")


def _field_yaml(name: str) -> str:
    return (
        "type: text-field\n"
        f"name: {name}\n"
        "description: Disposable BOLA replay field\n"
    )


def _element_yaml(name: str) -> str:
    return (
        "type: element\n"
        f"name: {name}\n"
        "description: Disposable BOLA replay element\n"
        "children:\n"
        "  - key: note\n"
        "    type: text-field\n"
        "    name: Note\n"
    )


def _template_yaml(name: str) -> str:
    return (
        "type: template\n"
        f"name: {name}\n"
        "description: Disposable BOLA replay template\n"
        "children:\n"
        "  - key: title\n"
        "    type: text-field\n"
        "    name: Title\n"
    )


def _value_constraint_yaml(name: str) -> str:
    return (
        "type: value-constraint\n"
        f"name: {name}\n"
        "description: Disposable BOLA replay value constraint\n"
        "datatype: xsd:string\n"
        "minLength: 3\n"
        "maxLength: 32\n"
        "regex: ^BOLA-[A-Z0-9]+$\n"
    )


def _instance_body(template_id: str, name: str) -> dict[str, Any]:
    return {
        "@context": {
            "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
            "xsd": "http://www.w3.org/2001/XMLSchema#",
            "pav": "http://purl.org/pav/",
            "schema": "http://schema.org/",
            "oslc": "http://open-services.net/ns/core#",
            "skos": "http://www.w3.org/2004/02/skos/core#",
            "rdfs:label": {"@type": "xsd:string"},
            "schema:isBasedOn": {"@type": "@id"},
            "schema:name": {"@type": "xsd:string"},
            "schema:description": {"@type": "xsd:string"},
            "pav:derivedFrom": {"@type": "@id"},
            "pav:createdOn": {"@type": "xsd:dateTime"},
            "pav:createdBy": {"@type": "@id"},
            "pav:lastUpdatedOn": {"@type": "xsd:dateTime"},
            "oslc:modifiedBy": {"@type": "@id"},
            "skos:notation": {"@type": "xsd:string"},
            "title": "https://schema.metadatacenter.org/properties/bola-title",
        },
        "title": {"@value": "Private User 1 secret value"},
        "schema:isBasedOn": template_id,
        "schema:name": name,
        "schema:description": "Disposable BOLA replay instance",
        "pav:createdOn": None,
        "pav:createdBy": None,
        "pav:lastUpdatedOn": None,
        "oslc:modifiedBy": None,
        "@id": None,
    }


def mint_resources(
    client: HttpClient,
    bases: dict[str, str],
    user1_tok: str,
    user1_sub: str,
    user2_tok: str,
    user2_sub: str,
    res: MintedResources,
) -> MintedResources:
    run_id = res.run_id
    u1_prof, u1_etag = fetch_user_profile(client, bases["user"], user1_tok, user1_sub)
    u2_prof, _ = fetch_user_profile(client, bases["user"], user2_tok, user2_sub)

    res.user1_id = u1_prof["@id"]
    res.user1_uuid = user1_sub
    res.user1_home_folder_id = u1_prof["homeFolderId"]
    res.user2_id = u2_prof["@id"]
    res.user2_uuid = user2_sub
    res.user2_home_folder_id = u2_prof["homeFolderId"]
    res.user1_etag = u1_etag
    h1 = {"Authorization": f"Bearer {user1_tok}"}

    # 1. Private folder under user1's home folder
    st, hdrs, txt = client.request(
        "POST",
        f"{bases['resource']}/folders",
        headers=h1,
        body={
            "folderId": res.user1_home_folder_id,
            "schema:name": f"BOLA Folder {run_id}",
            "schema:description": "Disposable BOLA replay folder",
        },
    )
    if st != 201:
        raise RuntimeError(f"Mint folder failed: HTTP {st}: {txt[:300]}")
    res.folder_id = json.loads(txt)["@id"]
    st, hdrs, _ = client.request("GET", f"{bases['resource']}/folders/{enc(res.folder_id)}", headers=h1)
    res.folder_etag = hdrs.get("etag", "")

    # 2. Private template-field
    st, _, txt = client.request(
        "POST",
        f"{bases['resource']}/template-fields?folder_id={enc(res.folder_id)}",
        headers=h1,
        body=_field_yaml(f"BOLA Field {run_id}"),
        content_type="application/yaml",
    )
    if st != 201:
        raise RuntimeError(f"Mint field failed: HTTP {st}: {txt[:300]}")
    res.field_id = json.loads(txt)["@id"]
    st, hdrs, txt = client.request("GET", f"{bases['resource']}/template-fields/{enc(res.field_id)}", headers=h1)
    res.field_etag = hdrs.get("etag", "")
    res.field_body = json.loads(txt)

    # 3. Private template-element
    st, _, txt = client.request(
        "POST",
        f"{bases['resource']}/template-elements?folder_id={enc(res.folder_id)}",
        headers=h1,
        body=_element_yaml(f"BOLA Element {run_id}"),
        content_type="application/yaml",
    )
    if st != 201:
        raise RuntimeError(f"Mint element failed: HTTP {st}: {txt[:300]}")
    res.element_id = json.loads(txt)["@id"]
    st, hdrs, txt = client.request("GET", f"{bases['resource']}/template-elements/{enc(res.element_id)}", headers=h1)
    res.element_etag = hdrs.get("etag", "")
    res.element_body = json.loads(txt)

    # 4. Private template
    st, _, txt = client.request(
        "POST",
        f"{bases['resource']}/templates?folder_id={enc(res.folder_id)}",
        headers=h1,
        body=_template_yaml(f"BOLA Template {run_id}"),
        content_type="application/yaml",
    )
    if st != 201:
        raise RuntimeError(f"Mint template failed: HTTP {st}: {txt[:300]}")
    res.template_id = json.loads(txt)["@id"]
    st, hdrs, txt = client.request("GET", f"{bases['resource']}/templates/{enc(res.template_id)}", headers=h1)
    res.template_etag = hdrs.get("etag", "")
    res.template_body = json.loads(txt)

    # 5. Private template-instance
    # Use the template's minted property IRI for `title` so validation passes cleanly.
    title_prop_iri = (
        res.template_body.get("properties", {})
        .get("@context", {})
        .get("properties", {})
        .get("title", {})
        .get("enum", ["https://schema.metadatacenter.org/properties/bola-title"])[0]
    )
    inst_payload = _instance_body(res.template_id, f"BOLA Instance {run_id}")
    inst_payload["@context"]["title"] = title_prop_iri
    st, _, txt = client.request(
        "POST",
        f"{bases['resource']}/template-instances?folder_id={enc(res.folder_id)}",
        headers=h1,
        body=inst_payload,
    )
    if st != 201:
        raise RuntimeError(f"Mint instance failed: HTTP {st}: {txt[:300]}")
    res.instance_id = json.loads(txt)["@id"]
    st, hdrs, txt = client.request("GET", f"{bases['resource']}/template-instances/{enc(res.instance_id)}", headers=h1)
    res.instance_etag = hdrs.get("etag", "")
    res.instance_body = json.loads(txt)

    # 6. Private value-constraint
    st, _, txt = client.request(
        "POST",
        f"{bases['resource']}/value-constraints?folder_id={enc(res.folder_id)}",
        headers=h1,
        body=_value_constraint_yaml(f"BOLA VC {run_id}"),
        content_type="application/yaml",
    )
    if st != 201:
        raise RuntimeError(f"Mint value-constraint failed: HTTP {st}: {txt[:300]}")
    res.value_constraint_id = json.loads(txt)["@id"]
    st, hdrs, txt = client.request(
        "GET", f"{bases['resource']}/value-constraints/{enc(res.value_constraint_id)}", headers=h1
    )
    res.value_constraint_etag = hdrs.get("etag", "")
    res.value_constraint_body = json.loads(txt)

    # 7. Private group owned/administered by user1 only
    st, _, txt = client.request(
        "POST",
        f"{bases['group']}/groups",
        headers=h1,
        body={
            "schema:name": f"BOLA Group {run_id}",
            "schema:description": "Disposable BOLA replay group",
        },
    )
    if st != 201:
        raise RuntimeError(f"Mint group failed: HTTP {st}: {txt[:300]}")
    res.group_id = json.loads(txt)["@id"]
    st, hdrs, _ = client.request("GET", f"{bases['group']}/groups/{enc(res.group_id)}", headers=h1)
    res.group_etag = hdrs.get("etag", "")
    st, hdrs, _ = client.request("GET", f"{bases['group']}/groups/{enc(res.group_id)}/users", headers=h1)
    res.group_users_etag = hdrs.get("etag", "")

    # 8. Throwaway API key owned by user1
    key_desc = f"BOLA throwaway key {run_id}"
    st, _, txt = client.request(
        "POST",
        f"{bases['user']}/users/{enc(res.user1_uuid)}/api-keys",
        headers=h1,
        body={"description": key_desc},
    )
    if st != 201:
        raise RuntimeError(f"Mint api-key failed: HTTP {st}: {txt[:300]}")
    for k in json.loads(txt).get("apiKeys", []):
        if k.get("description") == key_desc:
            res.api_key_id = k["id"]
            break

    # 9. Private message addressed to user1 (from user1)
    msg_subject = f"BOLA private message {run_id}"
    st, _, txt = client.request(
        "POST",
        f"{bases['messaging']}/messages",
        headers=h1,
        body={
            "to": {"@id": res.user1_id, "recipientType": "user"},
            "subject": msg_subject,
            "body": "Private message for User 1 only",
        },
    )
    if st in (200, 201):
        st2, _, txt2 = client.request("GET", f"{bases['messaging']}/messages?limit=500", headers=h1)
        if st2 == 200:
            for m in json.loads(txt2).get("messages", []):
                if m.get("subject") == msg_subject:
                    res.message_id = str(m["id"])
                    _, mhdrs, _ = client.request(
                        "GET", f"{bases['messaging']}/messages/{enc(res.message_id)}", headers=h1
                    )
                    res.message_etag = mhdrs.get("etag", "")
                    break

    # 10. Root category (for admin-only write/permission checks)
    st, hdrs, txt = client.request("GET", f"{bases['resource']}/categories/root", headers=h1)
    if st == 200:
        res.root_category_id = json.loads(txt).get("@id", "")
        if res.root_category_id:
            _, chdrs, _ = client.request(
                "GET", f"{bases['resource']}/categories/{enc(res.root_category_id)}", headers=h1
            )
            res.root_category_etag = chdrs.get("etag", "")

    return res


def cleanup_resources(
    client: HttpClient,
    bases: dict[str, str],
    user1_tok: str,
    res: MintedResources,
) -> list[str]:
    errors: list[str] = []
    h1 = {"Authorization": f"Bearer {user1_tok}"}

    def _delete(service: str, path: str, etag: Optional[str] = None) -> None:
        hdrs = dict(h1)
        if etag:
            hdrs["If-Match"] = etag
        else:
            # Refresh current ETag if needed
            st_g, gh, _ = client.request("GET", f"{bases[service]}{path}", headers=h1)
            if st_g == 200 and gh.get("etag"):
                hdrs["If-Match"] = gh["etag"]
        st, _, txt = client.request("DELETE", f"{bases[service]}{path}", headers=hdrs)
        if st not in (200, 204, 404):
            errors.append(f"Cleanup DELETE {service}{path} failed: HTTP {st}: {txt[:160]}")

    if res.instance_id:
        _delete("resource", f"/template-instances/{enc(res.instance_id)}")
    if res.template_id:
        _delete("resource", f"/templates/{enc(res.template_id)}")
    if res.element_id:
        _delete("resource", f"/template-elements/{enc(res.element_id)}")
    if res.field_id:
        _delete("resource", f"/template-fields/{enc(res.field_id)}")
    if res.value_constraint_id:
        _delete("resource", f"/value-constraints/{enc(res.value_constraint_id)}")
    if res.folder_id:
        _delete("resource", f"/folders/{enc(res.folder_id)}")
    if res.group_id:
        _delete("group", f"/groups/{enc(res.group_id)}")
    if res.api_key_id:
        st, _, txt = client.request(
            "DELETE",
            f"{bases['user']}/users/{enc(res.user1_uuid)}/api-keys/{enc(res.api_key_id)}",
            headers=h1,
        )
        if st not in (200, 204, 404):
            errors.append(f"Cleanup DELETE api-key failed: HTTP {st}: {txt[:160]}")

    return errors


def build_probes(res: MintedResources) -> list[Probe]:
    probes: list[Probe] = []

    def add_both(
        pid: str,
        service: str,
        method: str,
        path: str,
        *,
        body: Optional[Any] = None,
        content_type: Optional[str] = None,
        if_match: Optional[str] = None,
        user2_expected: tuple[int, ...] = (401, 403, 404),
        anon_expected: tuple[int, ...] = (401, 403, 404),
        note: str = "",
    ) -> None:
        probes.append(
            Probe(
                id=f"{pid}:user2",
                service=service,
                method=method,
                path=path,
                actor="user2",
                expected_statuses=user2_expected,
                body=body,
                content_type=content_type,
                if_match=if_match,
                note=note,
            )
        )
        probes.append(
            Probe(
                id=f"{pid}:anon",
                service=service,
                method=method,
                path=path,
                actor="anonymous",
                expected_statuses=anon_expected,
                body=body,
                content_type=content_type,
                if_match=if_match,
                note=note,
            )
        )

    perm_escalation_body = {
        "owner": {"@id": res.user1_id},
        "userPermissions": [{"user": {"@id": res.user2_id}, "role": "write"}],
        "groupPermissions": [],
    }
    perm_patch_body = {"newOwnerId": res.user2_id}
    pub_patch_body = {"newVersion": "1.0.0"}
    ann_patch_body = {"doi": "https://doi.org/10.5555/bola-probe"}

    # ── 1. Resource Server: Artifacts (fields, elements, templates, instances, value-constraints)
    artifact_specs = [
        ("field", "template-fields", res.field_id, res.field_etag, res.field_body, True, False, False),
        ("element", "template-elements", res.element_id, res.element_etag, res.element_body, True, False, False),
        ("template", "templates", res.template_id, res.template_etag, res.template_body, True, True, False),
        ("instance", "template-instances", res.instance_id, res.instance_etag, res.instance_body, False, False, False),
        (
            "value-constraint",
            "value-constraints",
            res.value_constraint_id,
            res.value_constraint_etag,
            res.value_constraint_body,
            True,
            True,
            True,
        ),
    ]
    for kind, coll, aid, etag, abody, has_versions, has_refs, is_vc in artifact_specs:
        if not aid:
            continue
        base_p = f"/{coll}/{enc(aid)}"
        add_both(f"resource:{kind}:get", "resource", "GET", base_p)
        add_both(f"resource:{kind}:details", "resource", "GET", f"{base_p}/details")
        add_both(f"resource:{kind}:download", "resource", "GET", f"{base_p}/download")
        add_both(f"resource:{kind}:report", "resource", "GET", f"{base_p}/report")
        add_both(f"resource:{kind}:permissions:get", "resource", "GET", f"{base_p}/permissions")
        add_both(
            f"resource:{kind}:permissions:put",
            "resource",
            "PUT",
            f"{base_p}/permissions",
            body=perm_escalation_body,
            if_match="*",
        )
        add_both(
            f"resource:{kind}:permissions:patch",
            "resource",
            "PATCH",
            f"{base_p}/permissions",
            body=perm_patch_body,
            if_match="*",
        )
        add_both(
            f"resource:{kind}:put",
            "resource",
            "PUT",
            base_p,
            body=abody,
            if_match=etag or "*",
        )
        add_both(
            f"resource:{kind}:patch",
            "resource",
            "PATCH",
            base_p,
            body={"schema:description": "BOLA mutated"},
            content_type="application/merge-patch+json",
            if_match=etag or "*",
        )
        add_both(
            f"resource:{kind}:delete",
            "resource",
            "DELETE",
            base_p,
            if_match=etag or "*",
        )
        if not is_vc:
            add_both(
                f"resource:{kind}:annotations:patch",
                "resource",
                "PATCH",
                f"{base_p}/annotations",
                body=ann_patch_body,
                if_match=etag or "*",
            )
        if has_versions:
            add_both(f"resource:{kind}:versions", "resource", "GET", f"{base_p}/versions")
            add_both(
                f"resource:{kind}:publication:patch",
                "resource",
                "PATCH",
                f"{base_p}/publication",
                body=pub_patch_body,
                if_match=etag or "*",
            )
        if has_refs:
            add_both(f"resource:{kind}:references", "resource", "GET", f"{base_p}/references")
        if is_vc:
            add_both(f"resource:{kind}:expand", "resource", "GET", f"{base_p}/expand")
            add_both(f"resource:{kind}:diff", "resource", "GET", f"{base_p}/diff?against={enc(aid)}")
            add_both(
                f"resource:{kind}:validate-term",
                "resource",
                "POST",
                f"{base_p}/validate-term",
                body={"value": "SP-1234"},
            )

        # Open endpoints on resource-server for PRIVATE (non-open) resources!
        add_both(f"resource:open:{kind}:get", "resource", "GET", f"/open/{coll}/{enc(aid)}")
        if is_vc:
            add_both(f"resource:open:{kind}:download", "resource", "GET", f"/open/{coll}/{enc(aid)}/download")
            add_both(f"resource:open:{kind}:expand", "resource", "GET", f"/open/{coll}/{enc(aid)}/expand")

        # OpenView server for PRIVATE (non-open) resources!
        add_both(f"openview:{kind}:get", "openview", "GET", f"/{coll}/{enc(aid)}")
        if is_vc:
            add_both(f"openview:{kind}:download", "openview", "GET", f"/{coll}/{enc(aid)}/download")
            add_both(f"openview:{kind}:expand", "openview", "GET", f"/{coll}/{enc(aid)}/expand")

        # Repo server for PRIVATE resources!
        add_both(f"repo:{kind}:get", "repo", "GET", f"/{coll}/{enc(aid)}")

        # Direct artifact-server boundary (NO X-CEDAR-Artifact-Service-Key header!)
        for boundary_actor in ("user1-no-service-key", "user2-no-service-key", "anonymous"):
            probes.append(
                Probe(
                    id=f"artifact-boundary:{kind}:get:{boundary_actor}",
                    service="artifact",
                    method="GET",
                    path=f"/{coll}/{enc(aid)}",
                    actor=boundary_actor,
                    expected_statuses=(401, 403),
                    note="Direct artifact-server call without internal service key",
                )
            )
            probes.append(
                Probe(
                    id=f"artifact-boundary:{kind}:delete:{boundary_actor}",
                    service="artifact",
                    method="DELETE",
                    path=f"/{coll}/{enc(aid)}",
                    actor=boundary_actor,
                    expected_statuses=(401, 403, 405),
                    note="Direct artifact-server delete without internal service key",
                )
            )

    # ── 2. Resource Server: Folders (private subfolder + user1 home folder)
    if res.folder_id:
        fp = f"/folders/{enc(res.folder_id)}"
        add_both("resource:folder:get", "resource", "GET", fp)
        add_both("resource:folder:details", "resource", "GET", f"{fp}/details")
        add_both("resource:folder:contents", "resource", "GET", f"{fp}/contents")
        add_both("resource:folder:contents-extract", "resource", "GET", f"{fp}/contents-extract")
        add_both("resource:folder:permissions:get", "resource", "GET", f"{fp}/permissions")
        add_both(
            "resource:folder:permissions:put",
            "resource",
            "PUT",
            f"{fp}/permissions",
            body=perm_escalation_body,
            if_match="*",
        )
        add_both(
            "resource:folder:permissions:patch",
            "resource",
            "PATCH",
            f"{fp}/permissions",
            body=perm_patch_body,
            if_match="*",
        )
        add_both(
            "resource:folder:put",
            "resource",
            "PUT",
            fp,
            body={"schema:name": "BOLA Hijacked Folder", "schema:description": "hijacked"},
            if_match=res.folder_etag or "*",
        )
        add_both(
            "resource:folder:patch",
            "resource",
            "PATCH",
            fp,
            body={"schema:description": "BOLA patched"},
            content_type="application/merge-patch+json",
            if_match=res.folder_etag or "*",
        )
        add_both("resource:folder:deletion:get", "resource", "GET", f"{fp}/deletion")
        add_both("resource:folder:deletion:post", "resource", "POST", f"{fp}/deletion", body={})
        add_both("resource:folder:delete", "resource", "DELETE", fp, if_match=res.folder_etag or "*")
        add_both(
            "resource:folder:create-child",
            "resource",
            "POST",
            "/folders",
            body={"folderId": res.folder_id, "schema:name": "BOLA Sneaked Subfolder"},
        )
        add_both(
            "resource:folder:create-field-inside",
            "resource",
            "POST",
            f"/template-fields?folder_id={enc(res.folder_id)}",
            body=_field_yaml("BOLA Sneaked Field"),
            content_type="application/yaml",
        )
        add_both("resource:open:folder:get", "resource", "GET", f"/open/folders/{enc(res.folder_id)}")
        add_both("openview:folder:get", "openview", "GET", f"/folders/{enc(res.folder_id)}")

    if res.user1_home_folder_id:
        hp = f"/folders/{enc(res.user1_home_folder_id)}"
        add_both("resource:home-folder:get", "resource", "GET", hp)
        add_both("resource:home-folder:contents", "resource", "GET", f"{hp}/contents")
        add_both("resource:home-folder:permissions:get", "resource", "GET", f"{hp}/permissions")

    # ── 3. Resource Server: Commands, Drafts, Update Checks, Inclusion Subgraphs, Categories, Jobs
    if res.template_id and res.folder_id:
        # Indirect cross-tenant template BOLA probes: User 2 attempts to instantiate or validate
        # against User 1's private template in User 2's own folder (JSON, YAML, and composite).
        private_inst_json = _instance_body(res.template_id, "BOLA Cross-Tenant Instance")
        private_inst_yaml = (
            f"type: instance\nname: BOLA Cross-Tenant YAML\nisBasedOn: {res.template_id}\n"
        )
        add_both(
            "resource:indirect:create-instance-json-private-template",
            "resource",
            "POST",
            f"/template-instances?folder_id={enc(res.user2_home_folder_id)}",
            body=private_inst_json,
        )
        add_both(
            "resource:indirect:create-instance-yaml-private-template",
            "resource",
            "POST",
            f"/template-instances?folder_id={enc(res.user2_home_folder_id)}",
            body=private_inst_yaml,
            content_type="application/yaml",
        )
        add_both(
            "resource:indirect:validate-instance-json-private-template",
            "resource",
            "POST",
            "/artifact-validations/instance",
            body=private_inst_json,
        )
        add_both(
            "resource:indirect:validate-instance-yaml-private-template",
            "resource",
            "POST",
            "/artifact-validations/instance",
            body=private_inst_yaml,
            content_type="application/yaml",
        )
        add_both(
            "resource:indirect:validate-instance-composite-no-schema-private-template",
            "resource",
            "POST",
            "/artifact-validations/instance",
            body={"instance": {"@context": {}, "schema:isBasedOn": res.template_id}},
        )
        add_both(
            "resource:cmd:copy-artifact-from-u1",
            "resource",
            "POST",
            "/command/copy-artifact-to-folder",
            body={
                "@id": res.template_id,
                "targetFolderId": res.user2_home_folder_id,
                "nameTemplate": "Copy of {{name}}",
            },
        )
        add_both(
            "resource:cmd:move-artifact-from-u1",
            "resource",
            "POST",
            "/command/move-resource-to-folder",
            body={"@id": res.template_id, "targetFolderId": res.user2_home_folder_id},
        )
        add_both(
            "resource:cmd:create-draft-u1-template",
            "resource",
            "POST",
            "/command/create-draft-artifact",
            body={"@id": res.template_id, "newVersion": "0.0.2", "folderId": res.user2_home_folder_id},
        )
        add_both(
            "resource:template-drafts:post",
            "resource",
            "POST",
            f"/template-drafts/{enc(res.template_id)}",
            body={"version": "0.0.2"},
        )
        add_both(
            "resource:template-update-checks:post",
            "resource",
            "POST",
            f"/template-update-checks/{enc(res.template_id)}",
            body={},
        )
        add_both(
            "resource:inclusion-subgraphs:query",
            "resource",
            "POST",
            "/inclusion-subgraphs/query",
            body={"@id": res.element_id, "elements": {}, "templates": {}},
            note="Check whether private artifact IDs leak in inclusion-subgraph query",
        )
        add_both(
            "resource:cmd:update-inclusion-subgraph",
            "resource",
            "POST",
            "/command/update-inclusion-subgraph",
            body={"@id": res.element_id, "elements": {}, "templates": {}},
        )
        if res.root_category_id:
            add_both(
                "resource:cmd:attach-categories",
                "resource",
                "POST",
                "/command/attach-categories",
                body={"artifactId": res.template_id, "categoryIds": [res.root_category_id]},
            )
            add_both(
                "resource:cmd:detach-categories",
                "resource",
                "POST",
                "/command/detach-categories",
                body={"artifactId": res.template_id, "categoryIds": [res.root_category_id]},
            )
            cp = f"/categories/{enc(res.root_category_id)}"
            add_both(
                "resource:category:put",
                "resource",
                "PUT",
                cp,
                body={"schema:name": "BOLA Category", "schema:description": "hijacked"},
                if_match=res.root_category_etag or "*",
            )
            add_both(
                "resource:category:patch",
                "resource",
                "PATCH",
                cp,
                body={"schema:description": "hijacked"},
                content_type="application/merge-patch+json",
                if_match=res.root_category_etag or "*",
            )
            add_both("resource:category:delete", "resource", "DELETE", cp, if_match=res.root_category_etag or "*")
            add_both(
                "resource:category:permissions:put",
                "resource",
                "PUT",
                f"{cp}/permissions",
                body=perm_escalation_body,
                if_match="*",
            )
            add_both(
                "resource:category:permissions:patch",
                "resource",
                "PATCH",
                f"{cp}/permissions",
                body=perm_patch_body,
                if_match="*",
            )
            add_both(
                "resource:category:create",
                "resource",
                "POST",
                "/categories",
                body={
                    "parentCategoryId": res.root_category_id,
                    "schema:name": "BOLA Cat",
                    "schema:description": "BOLA unauthorized category",
                },
            )

    # Admin-only resource commands & operational routes
    for cmd_path in (
        "/command/generate-empty-search-index",
        "/command/regenerate-search-index",
        "/command/load-valuesets-ontology",
        "/command/auth-user-callback",
    ):
        add_both(f"resource:admin-cmd:{cmd_path.split('/')[-1]}", "resource", "POST", cmd_path, body={})

    add_both("resource:monitor:artifact-counts", "resource", "GET", "/monitor/artifact-counts")
    # GET /jobs and GET /jobs/{id} on resource-server are intentionally LoggedIn-only (see
    # AdminCommandAuthorizationMatrixTest); anonymous callers must still be refused, and reset is admin-only.
    probes.append(
        Probe(
            id="resource:jobs:list:anon",
            service="resource",
            method="GET",
            path="/jobs",
            actor="anonymous",
            expected_statuses=(401, 403),
        )
    )
    probes.append(
        Probe(
            id="resource:jobs:get:anon",
            service="resource",
            method="GET",
            path="/jobs/00000000-0000-0000-0000-000000000000",
            actor="anonymous",
            expected_statuses=(401, 403),
        )
    )
    add_both("resource:jobs:reset", "resource", "POST", "/jobs/00000000-0000-0000-0000-000000000000/reset", body={})

    # ── 4. User Server: User 1's profile, summary, and API key management
    u1_path = f"/users/{enc(res.user1_uuid)}"
    add_both("user:profile:get", "user", "GET", u1_path)
    add_both("user:summary:get", "user", "GET", f"{u1_path}/summary")
    add_both(
        "user:profile:patch",
        "user",
        "PATCH",
        u1_path,
        body={"uiPreferences": {"bola": True}},
        if_match=res.user1_etag or "*",
    )
    add_both(
        "user:api-keys:create",
        "user",
        "POST",
        f"{u1_path}/api-keys",
        body={"description": "BOLA stolen key"},
    )
    if res.api_key_id:
        add_both(
            "user:api-keys:regenerate",
            "user",
            "POST",
            f"{u1_path}/api-keys/{enc(res.api_key_id)}/regenerate",
            body={},
        )
        add_both(
            "user:api-keys:delete",
            "user",
            "DELETE",
            f"{u1_path}/api-keys/{enc(res.api_key_id)}",
        )

    # ── 5. Group Server: User 1's private group
    # Note: GET /groups and GET /groups/{id} are intentionally visible to any user with GROUP_READ
    # (for sharing dialogs); roster (/users) and every mutation require group administrator role.
    if res.group_id:
        gp = f"/groups/{enc(res.group_id)}"
        probes.append(
            Probe(
                id="group:get:anon",
                service="group",
                method="GET",
                path=gp,
                actor="anonymous",
                expected_statuses=(401, 403),
            )
        )
        add_both("group:users:get", "group", "GET", f"{gp}/users")
        add_both(
            "group:users:put",
            "group",
            "PUT",
            f"{gp}/users",
            body={
                "users": [
                    {"user": {"@id": res.user1_id}, "administrator": True, "member": True},
                    {"user": {"@id": res.user2_id}, "administrator": True, "member": True},
                ]
            },
            if_match=res.group_users_etag or "*",
        )
        add_both(
            "group:put",
            "group",
            "PUT",
            gp,
            body={"schema:name": "BOLA Hijacked Group", "schema:description": "hijacked"},
            if_match=res.group_etag or "*",
        )
        add_both(
            "group:patch",
            "group",
            "PATCH",
            gp,
            body={"schema:description": "BOLA patched"},
            content_type="application/merge-patch+json",
            if_match=res.group_etag or "*",
        )
        add_both("group:delete", "group", "DELETE", gp, if_match=res.group_etag or "*")
        # Note: /membership/me is the caller's own membership check; anonymous must be 401.
        probes.append(
            Probe(
                id="group:membership-me:anon",
                service="group",
                method="GET",
                path=f"{gp}/membership/me",
                actor="anonymous",
                expected_statuses=(401, 403),
            )
        )

    # ── 6. Messaging Server: User 1's private message
    if res.message_id:
        mp = f"/messages/{enc(res.message_id)}"
        add_both("messaging:message:get", "messaging", "GET", mp)
        add_both(
            "messaging:message:patch",
            "messaging",
            "PATCH",
            mp,
            body={"notificationStatus": "notified"},
            content_type="application/merge-patch+json",
            if_match=res.message_etag or "*",
        )
    probes.append(
        Probe(
            id="messaging:list:anon",
            service="messaging",
            method="GET",
            path="/messages",
            actor="anonymous",
            expected_statuses=(401, 403),
        )
    )
    probes.append(
        Probe(
            id="messaging:summary:anon",
            service="messaging",
            method="GET",
            path="/messages/summary",
            actor="anonymous",
            expected_statuses=(401, 403),
        )
    )

    # ── 7. Worker Server: Admin/operational routes
    add_both("worker:jobs:list", "worker", "GET", "/jobs")
    add_both("worker:jobs:get", "worker", "GET", "/jobs/00000000-0000-0000-0000-000000000000")
    add_both("worker:cmd:regen-subgraph", "worker", "POST", "/command/regenerate-inclusion-subgraph", body={})

    # ── 8. Monitor Server: Admin-only routes including direct resource inspection!
    monitor_gets = [
        ("monitor:resources:counts", "/resources/counts"),
        ("monitor:resources:counts-os", "/resources/counts/opensearch"),
        ("monitor:resources:lookup", f"/resources/lookup?id={enc(res.template_id)}"),
        ("monitor:resources:template", f"/resources/templates/{enc(res.template_id)}"),
        ("monitor:resources:element", f"/resources/template-elements/{enc(res.element_id)}"),
        ("monitor:resources:field", f"/resources/template-fields/{enc(res.field_id)}"),
        ("monitor:resources:instance", f"/resources/template-instances/{enc(res.instance_id)}"),
        ("monitor:resources:vc", f"/resources/value-constraints/{enc(res.value_constraint_id)}"),
        ("monitor:resources:folder", f"/resources/folders/{enc(res.folder_id)}"),
        ("monitor:resources:group", f"/resources/groups/{enc(res.group_id)}"),
        ("monitor:resources:user", f"/resources/users/{enc(res.user1_id)}"),
        ("monitor:logs:boards", "/logs/boards"),
        ("monitor:logs:usage-summary", "/logs/usage/summary"),
        ("monitor:logs:explorer-requests", "/logs/explorer/requests"),
        ("monitor:mysql:counts", "/mysql/counts"),
        ("monitor:redis:queue-counts", "/redis/queue-counts"),
        ("monitor:host:disk", "/host/disk"),
        ("monitor:host:git", "/host/git"),
        ("monitor:worker:lag", "/worker/lag"),
        ("monitor:jobs:list", "/jobs"),
        ("monitor:env:declarations", "/environment-model/declarations"),
        ("monitor:server-report:env", "/server-report/resource/environment"),
        ("monitor:server-report:config", "/server-report/resource/configuration"),
    ]
    for pid, path in monitor_gets:
        add_both(pid, "monitor", "GET", path)
    add_both("monitor:logs:query", "monitor", "POST", "/logs/query", body={"limit": 1})
    add_both("monitor:cmd:regen-search", "monitor", "POST", "/command/regenerate-search-index", body={})

    # ── 9. Bridge Server: DOI form & minting on User 1's private template
    if res.template_id:
        add_both(
            "bridge:datacite:doi-form",
            "bridge",
            "GET",
            f"/datacite/doi-form?source_artifact_id={enc(res.template_id)}",
        )
        add_both(
            "bridge:datacite:dois:post",
            "bridge",
            "POST",
            "/datacite/dois",
            body={"sourceArtifactId": res.template_id, "state": "draft", "metadata": {}},
        )
    probes.append(
        Probe(
            id="bridge:datacite:doi-metadata:anon",
            service="bridge",
            method="GET",
            path=f"/datacite/doi-metadata/{enc('10.5555/nonexistent-bola-check')}",
            actor="anonymous",
            expected_statuses=(401, 403),
        )
    )

    # ── 10. Terminology Server: Admin-only report
    add_both("terminology:report:get", "terminology", "GET", "/terminology-report")

    # ── 11. Insight endpoints across every microservice (admin-only!)
    for svc in SERVICE_PORTS:
        add_both(f"{svc}:insight:full", svc, "GET", "/insight/full")
        add_both(f"{svc}:insight:system", svc, "GET", "/insight/system")

    return probes


def execute_probes(
    client: HttpClient,
    bases: dict[str, str],
    probes: list[Probe],
    user1_tok: str,
    user2_tok: str,
) -> list[ProbeResult]:
    results: list[ProbeResult] = []
    for p in probes:
        headers: dict[str, str] = {}
        if p.actor in ("user2", "user2-no-service-key"):
            headers["Authorization"] = f"Bearer {user2_tok}"
        elif p.actor == "user1-no-service-key":
            headers["Authorization"] = f"Bearer {user1_tok}"
        if p.if_match:
            headers["If-Match"] = p.if_match

        url = f"{bases[p.service]}{p.path}"
        try:
            status, _resp_headers, text = client.request(
                p.method,
                url,
                headers=headers,
                body=p.body,
                content_type=p.content_type,
            )
        except Exception as exc:
            results.append(
                ProbeResult(
                    id=p.id,
                    service=p.service,
                    method=p.method,
                    path=p.path,
                    actor=p.actor,
                    expected_statuses=list(p.expected_statuses),
                    actual_status=None,
                    outcome="network_error",
                    detail=str(exc),
                    note=p.note,
                )
            )
            continue

        snippet = text.replace("\n", " ")[:240]
        if status in p.expected_statuses:
            outcome = "pass"
        elif 200 <= status < 300:
            outcome = "bola"
        elif status >= 500:
            outcome = "server_error"
        else:
            outcome = "unexpected_status"

        results.append(
            ProbeResult(
                id=p.id,
                service=p.service,
                method=p.method,
                path=p.path,
                actor=p.actor,
                expected_statuses=list(p.expected_statuses),
                actual_status=status,
                outcome=outcome,
                detail="" if outcome == "pass" else snippet,
                note=p.note,
            )
        )
    return results


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Cross-tenant BOLA/IDOR replay check across CEDAR microservices.")
    parser.add_argument("--cedar-home", type=Path, default=Path(os.environ.get("CEDAR_HOME", Path.home() / "CEDAR")))
    parser.add_argument("--host", default=os.environ.get("CEDAR_HOST", DEFAULT_HOST))
    parser.add_argument(
        "--keycloak-base",
        default=os.environ.get("CEDAR_KEYCLOAK_BASE", "http://127.0.0.1:8080"),
    )
    parser.add_argument("--keycloak-realm", default=os.environ.get("CEDAR_KEYCLOAK_REALM", "CEDAR"))
    parser.add_argument("--user1-login", default=os.environ.get("CEDAR_FRONTEND_local_USER1_LOGIN", "test1@test.com"))
    parser.add_argument("--user1-password", default=os.environ.get("CEDAR_FRONTEND_local_USER1_PASSWORD", "test1"))
    parser.add_argument("--user2-login", default=os.environ.get("CEDAR_FRONTEND_local_USER2_LOGIN", "test2@test.com"))
    parser.add_argument("--user2-password", default=os.environ.get("CEDAR_FRONTEND_local_USER2_PASSWORD", "test2"))
    parser.add_argument("--http-local", action="store_true", help="Address all services on http://127.0.0.1:<port>.")
    parser.add_argument("--insecure-tls", action="store_true", help="Disable TLS verification for local .orgx certs.")
    parser.add_argument("--output", type=Path, help="Directory to write JSON report.")
    parser.add_argument("--plan", action="store_true", help="Print probe inventory with placeholder IDs without running.")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    bases = resolve_service_bases(args.host, dict(os.environ), use_http_local=args.http_local)

    if args.plan:
        placeholder = MintedResources(
            run_id="plan",
            user1_id=f"https://metadatacenter.org/users/00000000-0000-0000-0000-000000000001",
            user1_uuid="00000000-0000-0000-0000-000000000001",
            user1_home_folder_id=f"https://repo.{args.host}/folders/00000000-0000-0000-0000-000000000010",
            user2_id=f"https://metadatacenter.org/users/00000000-0000-0000-0000-000000000002",
            user2_uuid="00000000-0000-0000-0000-000000000002",
            user2_home_folder_id=f"https://repo.{args.host}/folders/00000000-0000-0000-0000-000000000020",
            folder_id=f"https://repo.{args.host}/folders/00000000-0000-0000-0000-000000000100",
            field_id=f"https://repo.{args.host}/template-fields/00000000-0000-0000-0000-000000000101",
            element_id=f"https://repo.{args.host}/template-elements/00000000-0000-0000-0000-000000000102",
            template_id=f"https://repo.{args.host}/templates/00000000-0000-0000-0000-000000000103",
            instance_id=f"https://repo.{args.host}/template-instances/00000000-0000-0000-0000-000000000104",
            value_constraint_id=f"https://repo.{args.host}/value-constraints/00000000-0000-0000-0000-000000000105",
            group_id=f"https://repo.{args.host}/groups/00000000-0000-0000-0000-000000000106",
            api_key_id="00000000-0000-0000-0000-000000000107",
            message_id="1",
            root_category_id=f"https://repo.{args.host}/categories/00000000-0000-0000-0000-000000000108",
        )
        probes = build_probes(placeholder)
        print(
            json.dumps(
                {
                    "bases": bases,
                    "probeCount": len(probes),
                    "probes": [
                        {
                            "id": p.id,
                            "service": p.service,
                            "method": p.method,
                            "path": p.path,
                            "actor": p.actor,
                            "expectedStatuses": list(p.expected_statuses),
                        }
                        for p in probes
                    ],
                },
                indent=2,
            )
        )
        return 0

    client = HttpClient(insecure_tls=args.insecure_tls)
    user1_tok, user1_sub = keycloak_token(
        client, args.keycloak_base, args.keycloak_realm, args.user1_login, args.user1_password
    )
    user2_tok, user2_sub = keycloak_token(
        client, args.keycloak_base, args.keycloak_realm, args.user2_login, args.user2_password
    )

    minted = MintedResources(
        run_id=f"bola-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}",
        user1_id="",
        user1_uuid=user1_sub,
        user1_home_folder_id="",
        user2_id="",
        user2_uuid=user2_sub,
        user2_home_folder_id="",
    )
    cleanup_errors: list[str] = []
    results: list[ProbeResult] = []
    try:
        mint_resources(client, bases, user1_tok, user1_sub, user2_tok, user2_sub, minted)
        probes = build_probes(minted)
        results = execute_probes(client, bases, probes, user1_tok, user2_tok)
    finally:
        cleanup_errors = cleanup_resources(client, bases, user1_tok, minted)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = args.output or (args.cedar_home / ".cedar" / "reports" / "bola-replay" / stamp)
    report_dir.mkdir(parents=True, exist_ok=True)

    counts = {
        "total": len(results),
        "pass": sum(1 for r in results if r.outcome == "pass"),
        "bola": sum(1 for r in results if r.outcome == "bola"),
        "server_error": sum(1 for r in results if r.outcome == "server_error"),
        "unexpected_status": sum(1 for r in results if r.outcome == "unexpected_status"),
        "network_error": sum(1 for r in results if r.outcome == "network_error"),
    }
    report = {
        "timestamp": stamp,
        "bases": bases,
        "counts": counts,
        "cleanupErrors": cleanup_errors,
        "failures": [asdict(r) for r in results if r.outcome != "pass"],
        "results": [asdict(r) for r in results],
    }
    report_path = report_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(
        f"BOLA replay complete: {counts['pass']}/{counts['total']} passed | "
        f"bola={counts['bola']} server_error={counts['server_error']} "
        f"unexpected={counts['unexpected_status']} network={counts['network_error']}"
    )
    for r in results:
        if r.outcome != "pass":
            print(
                f"  [{r.outcome.upper()}] {r.id} ({r.service} {r.method} {r.path}) "
                f"actor={r.actor} status={r.actual_status} expected={r.expected_statuses} :: {r.detail}"
            )
    if cleanup_errors:
        print("Cleanup errors:")
        for e in cleanup_errors:
            print(f"  - {e}")
    print(f"Report saved to {report_path}")
    return 0 if (counts["bola"] == 0 and counts["server_error"] == 0 and counts["unexpected_status"] == 0 and counts["network_error"] == 0 and not cleanup_errors) else 1


if __name__ == "__main__":
    raise SystemExit(main())
