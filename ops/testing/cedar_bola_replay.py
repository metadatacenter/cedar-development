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
or failures so probe payloads and authz-before-validation ordering can be verified. A response of any
status that discloses a private marker of User 1's (the zero-grant template's field name or private
value-constraint name) is reported as a leak. A route whose feature the deployment has switched off,
such as DataCite on the hosted stacks, is listed as switched off: nothing was checked and nothing failed.

Beyond the zero-grant set, the harness checks four ways a partial grant could be stretched:

  - Viewer escalation. A second, dedicated set of User 1 resources is shared with User 2 as Viewer.
    A positive control proves each grant took effect; every write, sharing, ownership, openness,
    publication, draft, move and propagation route must still refuse User 2 with 403.
  - Cross-tenant value-constraint use. User 2 references User 1's private definition from a new
    definition, and binds a field to it, through create, validation and conversion.
  - Group revocation. User 2 reads a folder and template through a group, is removed from the group,
    and must be refused at once.
  - MCP (optional, --check-mcp). The REST MCP server, authenticated with User 2's API key, must refuse
    User 1's private template, instance and folder without disclosing their content.

All minted disposable resources are deleted in a finally block, as is anything an unauthorized
probe managed to create.
"""

from __future__ import annotations

import argparse
import base64
import collections
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Optional, Sequence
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

YAML = "application/yaml"
MERGE_PATCH = "application/merge-patch+json"
# The model version a document holding a value-constraint binding must state (ValueConstraintModel).
BINDING_MODEL_VERSION = "1.7.0"

# Private markers of User 1's zero-grant set. No answer to User 2 or to an anonymous caller may contain them.
SECRET_FIELD_NAME = "superSecretFieldNameXYZ"
SECRET_INSTANCE_VALUE = "Private User 1 secret value"

# Roles as the resource server's ResourceRole spells them. A grant names one of viewer, editor or manager.
VIEWER_ROLE = "viewer"
ESCALATED_ROLE = "manager"

# The viewer set: what each resource is, where it lives, and whether it carries a version chain.
VIEWER_COLLECTIONS: dict[str, str] = {
    "folder": "folders",
    "field": "template-fields",
    "element": "template-elements",
    "template": "templates",
    "instance": "template-instances",
    "value-constraint": "value-constraints",
    "embedding-template": "templates",
}
VIEWER_ARTIFACT_KINDS: tuple[tuple[str, bool], ...] = (
    ("field", True),
    ("element", True),
    ("template", True),
    ("instance", False),
    ("value-constraint", True),
)
ARTIFACT_COLLECTIONS = frozenset(VIEWER_COLLECTIONS.values())

REVOCATION_REMOVAL_ID = "group-revocation:remove-member:user1"

# The REST tier's own fixtures, used to build a template that embeds an element.
E2E_FIXTURES = Path(__file__).resolve().parent.parent / "e2e" / "fixtures"

MCP_SERVER_NAME = "cedar-artifact-rest-mcp"
MCP_JAR_NAME = "cedar-artifact-rest-mcp.jar"

# The bridge server answers every signed-in caller with 400 and this errorKey while
# CEDAR_DATACITE_ENABLED is false, before it looks at the artifact. The hosted stacks run that way.
DATACITE_OFF = "dataCiteDOIDisabled"
MCP_PROTOCOL_VERSION = "2025-06-18"
MCP_HTTP_STATUS = re.compile(r"CEDAR returned HTTP (\d{3})")


@dataclass(frozen=True)
class Probe:
    id: str
    service: str
    method: str
    path: str
    actor: str  # "user2", "anonymous", "user1", "user1-no-service-key", "user2-no-service-key"
    expected_statuses: tuple[int, ...] = (401, 403, 404)
    body: Optional[Any] = None
    content_type: Optional[str] = None
    if_match: Optional[str] = None
    note: str = ""
    # Text the response must not contain, whatever its status.
    forbidden_substrings: tuple[str, ...] = ()
    # A create that must be refused. If it succeeds, the harness deletes what it made, as the actor.
    cleanup_created: bool = False
    # The errorKey with which the route answers 400 to every caller while its feature is switched off.
    switched_off_error_key: str = ""


@dataclass
class ProbeResult:
    id: str
    service: str
    method: str
    path: str
    actor: str
    expected_statuses: list[int]
    actual_status: Optional[int]
    # "pass", "bola", "leak", "server_error", "unexpected_status", "network_error", or "switched_off" for a
    # route whose feature the deployment has off. That route checked nothing, which is not a failure.
    outcome: str
    detail: str = ""
    note: str = ""


@dataclass
class SharedResource:
    """A disposable User 1 resource that a scenario shares with User 2 on purpose."""

    collection: str
    id: str = ""
    etag: str = ""
    permissions_etag: str = ""
    body: dict[str, Any] = field(default_factory=dict)

    @property
    def path(self) -> str:
        return f"/{self.collection}/{enc(self.id)}"


@dataclass(frozen=True)
class StrayResource:
    """A resource an unauthorized probe managed to create, to be deleted as the actor that created it."""

    service: str
    path: str
    actor: str


@dataclass(frozen=True)
class McpProbe:
    id: str
    tool: str
    arguments: dict[str, Any]
    # The HTTP status the tool must report from CEDAR. Empty: the tool must refuse before any request.
    expected_statuses: tuple[int, ...] = (401, 403, 404)
    forbidden_substrings: tuple[str, ...] = ()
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
    # The viewer set: a second, dedicated set of User 1 resources that User 2 holds as Viewer. The artifacts
    # sit in an unshared container folder, so each one's own grant is the only route to it.
    viewer_container_id: str = ""
    viewer: dict[str, SharedResource] = field(default_factory=dict)
    viewer_inclusion_request: dict[str, Any] = field(default_factory=dict)
    # The group-revocation set: a group User 2 joins and leaves, and the folder and template shared with it.
    revocation_group_id: str = ""
    revocation: dict[str, SharedResource] = field(default_factory=dict)
    # User 2's API key for the optional MCP check. Never written to the report.
    user2_api_key: str = field(default="", repr=False)
    # A throwaway key minted for User 2 when its profile holds none, deleted during cleanup.
    user2_api_key_id: str = ""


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


def _template_yaml(name: str, field_name: str = "Title") -> str:
    return (
        "type: template\n"
        f"name: {name}\n"
        "description: Disposable BOLA replay template\n"
        "children:\n"
        "  - key: title\n"
        "    type: text-field\n"
        f"    name: {field_name}\n"
    )


def _zero_grant_value_constraint_name(run_id: str) -> str:
    return f"BOLA VC {run_id}"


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


def _instance_body(template_id: str, name: str, value: str = SECRET_INSTANCE_VALUE) -> dict[str, Any]:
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
        "title": {"@value": value},
        "schema:isBasedOn": template_id,
        "schema:name": name,
        "schema:description": "Disposable BOLA replay instance",
        "pav:createdOn": None,
        "pav:createdBy": None,
        "pav:lastUpdatedOn": None,
        "oslc:modifiedBy": None,
        "@id": None,
    }


def _title_property_iri(template_body: dict[str, Any]) -> str:
    """The property IRI a template minted for its `title` field, so an instance of it validates cleanly."""
    return (
        template_body.get("properties", {})
        .get("@context", {})
        .get("properties", {})
        .get("title", {})
        .get("enum", ["https://schema.metadatacenter.org/properties/bola-title"])[0]
    )


def _reference_value_constraint_yaml(name: str, referenced_id: str, version: str) -> str:
    """A coded definition whose only operand references `referenced_id` at `version`."""
    return (
        "type: value-constraint\n"
        f"name: {name}\n"
        "description: Cross-tenant BOLA probe that references another user's definition\n"
        "datatype: iri\n"
        "values:\n"
        "  - type: reference\n"
        f"    id: {referenced_id}\n"
        f"    version: {version}\n"
    )


def _intersection_value_constraint_yaml(name: str, referenced_id: str, version: str) -> str:
    """A coded definition that intersects a class with a reference to `referenced_id` at `version`."""
    return (
        "type: value-constraint\n"
        f"name: {name}\n"
        "description: Cross-tenant BOLA probe that intersects with another user's definition\n"
        "datatype: iri\n"
        "values:\n"
        "  - type: intersection\n"
        "    of:\n"
        "      - type: term\n"
        "        vocabulary: {acronym: CL, system: bioportal}\n"
        "        termIri: http://purl.obolibrary.org/obo/CL_0000066\n"
        "        termLabel: epithelial cell\n"
        "      - type: reference\n"
        f"        id: {referenced_id}\n"
        f"        version: {version}\n"
    )


def _bound_field_yaml(name: str, constraint_id: str, version: str) -> str:
    """A text field bound to `constraint_id` at `version`, in the YAML form a create accepts."""
    return (
        "type: text-field\n"
        f"name: {name}\n"
        "description: Cross-tenant BOLA probe bound to another user's definition\n"
        "constraint:\n"
        f"  id: {constraint_id}\n"
        f"  version: {version}\n"
    )


def _bound_template_yaml(name: str, constraint_id: str, version: str) -> str:
    """A template whose only child is a text field bound to `constraint_id` at `version`."""
    return (
        "type: template\n"
        f"name: {name}\n"
        "description: Cross-tenant BOLA probe with a child bound to another user's definition\n"
        "children:\n"
        "  - key: code\n"
        "    type: text-field\n"
        "    name: Code\n"
        "    constraint:\n"
        f"      id: {constraint_id}\n"
        f"      version: {version}\n"
    )


def _bound_field_json(name: str, constraint_id: str, version: str) -> dict[str, Any]:
    """A minimal JSON text field, as the REST tier's fixture states one, bound through `_valueConstraintRef`.

    The `@type` lets the conversion route identify the body as a field, which it must do before it checks the
    binding. A bound document states the extended model version; any other is refused as model-version-conflict
    before the binding is resolved, so the probe would never reach the permission check.
    """
    return {
        "$schema": "http://json-schema.org/draft-04/schema#",
        "@id": None,
        "@type": "https://schema.metadatacenter.org/core/TemplateField",
        "@context": {
            "xsd": "http://www.w3.org/2001/XMLSchema#",
            "pav": "http://purl.org/pav/",
            "bibo": "http://purl.org/ontology/bibo/",
            "oslc": "http://open-services.net/ns/core#",
            "schema": "http://schema.org/",
            "skos": "http://www.w3.org/2004/02/skos/core#",
            "schema:name": {"@type": "xsd:string"},
            "schema:description": {"@type": "xsd:string"},
            "skos:prefLabel": {"@type": "xsd:string"},
            "skos:altLabel": {"@type": "xsd:string"},
            "pav:createdOn": {"@type": "xsd:dateTime"},
            "pav:createdBy": {"@type": "@id"},
            "pav:lastUpdatedOn": {"@type": "xsd:dateTime"},
            "oslc:modifiedBy": {"@type": "@id"},
        },
        "type": "object",
        "title": "Bound field schema",
        "description": "Cross-tenant BOLA probe bound to another user's definition",
        "_ui": {"inputType": "textfield"},
        "_valueConstraints": {"requiredValue": False, "recommendedValue": False},
        "_valueConstraintRef": {"id": constraint_id, "version": version},
        "properties": {
            "@type": {
                "oneOf": [
                    {"type": "string", "format": "uri"},
                    {
                        "type": "array",
                        "minItems": 1,
                        "items": {"type": "string", "format": "uri"},
                        "uniqueItems": True,
                    },
                ]
            },
            "@value": {"type": ["string", "null"]},
            "rdfs:label": {"type": ["string", "null"]},
        },
        "required": ["@value"],
        "schema:name": name,
        "schema:description": "Cross-tenant BOLA probe",
        "pav:createdOn": None,
        "pav:createdBy": None,
        "pav:lastUpdatedOn": None,
        "oslc:modifiedBy": None,
        "schema:schemaVersion": BINDING_MODEL_VERSION,
        "additionalProperties": False,
        "pav:version": "0.0.1",
        "bibo:status": "bibo:draft",
    }


def _embedding_template_json(element_body: dict[str, Any], name: str, fixture: Path) -> Optional[dict[str, Any]]:
    """A template that embeds `element_body` under one property, built as the REST inclusion suite builds it.

    Embedding the stored element, with its own @id, makes the resource server record an inclusion arc from the
    template to the element on create. Answers None when the minimal template fixture is not available.
    """
    if not fixture.is_file():
        return None
    tmpl = json.loads(fixture.read_text(encoding="utf-8"))
    key = "embeddedElement"
    tmpl["@id"] = None
    tmpl["schema:name"] = name
    tmpl.setdefault("properties", {})[key] = element_body
    tmpl["required"] = [*tmpl["required"], key] if isinstance(tmpl.get("required"), list) else [key]
    ui = tmpl.setdefault("_ui", {})
    ui["order"] = [*(ui.get("order") or []), key]
    ui["propertyLabels"] = {**(ui.get("propertyLabels") or {}), key: "Embedded Element"}
    ui["propertyDescriptions"] = {**(ui.get("propertyDescriptions") or {}), key: "Embedded by the BOLA replay"}
    context = tmpl["properties"].get("@context")
    if isinstance(context, dict) and isinstance(context.get("properties"), dict):
        context["properties"][key] = {"enum": [f"https://schema.metadatacenter.org/properties/{key}"]}
        if isinstance(context.get("required"), list):
            context["required"].append(key)
    return tmpl


def resource_permissions_request(
    owner_id: str,
    users: Sequence[tuple[str, str]] = (),
    groups: Sequence[tuple[str, str]] = (),
) -> dict[str, Any]:
    """The resource server's ResourcePermissionsRequest: a complete replacement of one resource's grants.

    `PUT /{collection}/{id}/permissions` takes it with the permissions ETag in If-Match. The owner is stated so
    that it is preserved. Both grant lists are always present, because the server refuses a document that omits
    either one. Each grant names a role: viewer, editor or manager.
    """
    return {
        "owner": {"@id": owner_id},
        "userPermissions": [{"user": {"@id": user_id}, "role": role} for user_id, role in users],
        "groupPermissions": [{"group": {"@id": group_id}, "role": role} for group_id, role in groups],
    }


def group_roster_request(members: Sequence[tuple[str, bool]]) -> dict[str, Any]:
    """The group server's roster replacement. Every listed user is a member, and the flag marks administrators."""
    return {
        "users": [
            {"user": {"@id": user_id}, "administrator": administrator, "member": True}
            for user_id, administrator in members
        ]
    }


def acl_grants(acl: dict[str, Any], role: str, *, user_id: str = "", group_id: str = "") -> bool:
    """Whether a permissions document grants `role` to the user or group."""
    if user_id:
        grants, principal, wanted = acl.get("userPermissions") or [], "user", user_id
    elif group_id:
        grants, principal, wanted = acl.get("groupPermissions") or [], "group", group_id
    else:
        return False
    return any(
        isinstance(grant, dict)
        and (grant.get(principal) or {}).get("@id") == wanted
        and grant.get("role") == role
        for grant in grants
    )


def private_secrets(res: "MintedResources", *, include_instance_value: bool = False) -> tuple[str, ...]:
    """The markers of User 1's zero-grant set that no answer to another caller may contain.

    The instance value is excluded by default because several probes submit it themselves.
    """
    secrets = [SECRET_FIELD_NAME]
    if res.value_constraint_id:
        secrets.append(_zero_grant_value_constraint_name(res.run_id))
    if include_instance_value:
        secrets.append(SECRET_INSTANCE_VALUE)
    return tuple(secrets)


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

    # 4. Private template. Its field carries the secret name that no answer to another caller may disclose.
    st, _, txt = client.request(
        "POST",
        f"{bases['resource']}/templates?folder_id={enc(res.folder_id)}",
        headers=h1,
        body=_template_yaml(f"BOLA Template {run_id}", field_name=SECRET_FIELD_NAME),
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
    inst_payload = _instance_body(res.template_id, f"BOLA Instance {run_id}")
    inst_payload["@context"]["title"] = _title_property_iri(res.template_body)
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
        body=_value_constraint_yaml(_zero_grant_value_constraint_name(run_id)),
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


def _create_folder(client: HttpClient, base: str, headers: dict[str, str], parent_id: str, name: str) -> str:
    st, _, txt = client.request(
        "POST",
        f"{base}/folders",
        headers=headers,
        body={"folderId": parent_id, "schema:name": name, "schema:description": "Disposable BOLA replay folder"},
    )
    if st != 201:
        raise RuntimeError(f"Mint folder {name!r} failed: HTTP {st}: {txt[:300]}")
    return json.loads(txt)["@id"]


def _create_artifact(
    client: HttpClient,
    base: str,
    headers: dict[str, str],
    collection: str,
    folder_id: str,
    body: Any,
    content_type: Optional[str] = None,
) -> str:
    st, _, txt = client.request(
        "POST",
        f"{base}/{collection}?folder_id={enc(folder_id)}",
        headers=headers,
        body=body,
        content_type=content_type,
    )
    if st != 201:
        raise RuntimeError(f"Mint {collection} failed: HTTP {st}: {txt[:300]}")
    return json.loads(txt)["@id"]


def _refresh_shared(client: HttpClient, base: str, headers: dict[str, str], shared: SharedResource) -> None:
    """Read the resource's current content, content ETag and permissions ETag as its owner."""
    st, hdrs, txt = client.request("GET", f"{base}{shared.path}", headers=headers)
    if st != 200:
        raise RuntimeError(f"Read {shared.path} failed: HTTP {st}: {txt[:200]}")
    shared.etag = hdrs.get("etag", "")
    shared.body = json.loads(txt) if txt else {}
    st, hdrs, _ = client.request("GET", f"{base}{shared.path}/permissions", headers=headers)
    shared.permissions_etag = hdrs.get("etag", "") if st == 200 else ""


def grant_permissions(
    client: HttpClient,
    base: str,
    headers: dict[str, str],
    path: str,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Replace the grants on `path` with `request`, conditional on its permissions ETag, and return the ACL."""
    st, hdrs, txt = client.request("GET", f"{base}{path}/permissions", headers=headers)
    etag = hdrs.get("etag", "")
    if st != 200 or not etag:
        raise RuntimeError(f"Read permissions of {path} failed: HTTP {st}: {txt[:200]}")
    st, _, txt = client.request(
        "PUT",
        f"{base}{path}/permissions",
        headers={**headers, "If-Match": etag},
        body=request,
    )
    if st != 200:
        raise RuntimeError(f"Grant on {path} failed: HTTP {st}: {txt[:300]}")
    return json.loads(txt)


def set_group_roster(
    client: HttpClient,
    group_base: str,
    headers: dict[str, str],
    group_id: str,
    members: Sequence[tuple[str, bool]],
) -> tuple[int, str]:
    """Replace a group's roster, conditional on the roster's current ETag. Answers the status and body."""
    url = f"{group_base}/groups/{enc(group_id)}/users"
    st, hdrs, txt = client.request("GET", url, headers=headers)
    etag = hdrs.get("etag", "")
    if st != 200 or not etag:
        return st, f"the roster read answered HTTP {st} without an ETag: {txt[:160]}"
    st, _, txt = client.request("PUT", url, headers={**headers, "If-Match": etag}, body=group_roster_request(members))
    return st, txt


def mint_viewer_resources(
    client: HttpClient,
    bases: dict[str, str],
    user1_tok: str,
    res: MintedResources,
    fixtures: Path = E2E_FIXTURES,
) -> MintedResources:
    """Mint the viewer set and share each of its resources with User 2 as Viewer.

    The set never reuses the zero-grant resources. A shared folder carries the folder-level checks. The
    artifacts sit in a separate, unshared container, so the read control for each artifact proves its own
    grant rather than one inherited from a folder. Each grant is read back from the ACL the server returns,
    and one that did not take effect stops the run before any probe could pass vacuously.
    """
    base = bases["resource"]
    h1 = {"Authorization": f"Bearer {user1_tok}"}
    run_id = res.run_id

    res.viewer["folder"] = SharedResource(
        "folders", id=_create_folder(client, base, h1, res.user1_home_folder_id, f"BOLA Viewer Folder {run_id}")
    )
    res.viewer_container_id = _create_folder(
        client, base, h1, res.user1_home_folder_id, f"BOLA Viewer Container {run_id}"
    )

    for kind, body in (
        ("field", _field_yaml(f"BOLA Viewer Field {run_id}")),
        ("element", _element_yaml(f"BOLA Viewer Element {run_id}")),
        ("template", _template_yaml(f"BOLA Viewer Template {run_id}")),
        ("value-constraint", _value_constraint_yaml(f"BOLA Viewer VC {run_id}")),
    ):
        collection = VIEWER_COLLECTIONS[kind]
        res.viewer[kind] = SharedResource(
            collection, id=_create_artifact(client, base, h1, collection, res.viewer_container_id, body, YAML)
        )
        _refresh_shared(client, base, h1, res.viewer[kind])

    template = res.viewer["template"]
    instance = _instance_body(template.id, f"BOLA Viewer Instance {run_id}", value="Viewer-shared value")
    instance["@context"]["title"] = _title_property_iri(template.body)
    res.viewer["instance"] = SharedResource(
        "template-instances",
        id=_create_artifact(client, base, h1, "template-instances", res.viewer_container_id, instance),
    )

    # A template embedding the viewer element gives update-inclusion-subgraph a target to refuse.
    embedding = _embedding_template_json(
        res.viewer["element"].body, f"BOLA Viewer Embedding Template {run_id}", fixtures / "minimal-template.json"
    )
    if embedding is not None:
        res.viewer["embedding-template"] = SharedResource(
            "templates", id=_create_artifact(client, base, h1, "templates", res.viewer_container_id, embedding)
        )

    grant = resource_permissions_request(res.user1_id, users=[(res.user2_id, VIEWER_ROLE)])
    for kind, shared in res.viewer.items():
        acl = grant_permissions(client, base, h1, shared.path, grant)
        if not acl_grants(acl, VIEWER_ROLE, user_id=res.user2_id):
            raise RuntimeError(f"The Viewer grant on the {kind} did not take effect: {json.dumps(acl)[:300]}")
        _refresh_shared(client, base, h1, shared)

    # The owner's preview of the element's affected tree, with the embedding template selected for update. A
    # Viewer of both reads the same tree, so this is the request User 2 would send itself.
    if "embedding-template" in res.viewer:
        embedding_id = res.viewer["embedding-template"].id
        st, _, txt = client.request(
            "POST", f"{base}/inclusion-subgraphs/query", headers=h1, body={"@id": res.viewer["element"].id}
        )
        if st == 200:
            preview = json.loads(txt)
            selected = (preview.get("templates") or {}).get(embedding_id)
            if isinstance(selected, dict):
                selected["operation"] = "update"
                res.viewer_inclusion_request = preview
    return res


def mint_group_revocation_resources(
    client: HttpClient,
    bases: dict[str, str],
    user1_tok: str,
    res: MintedResources,
) -> MintedResources:
    """Mint a group that holds User 2, and a folder and template shared with that group as Viewer."""
    base = bases["resource"]
    h1 = {"Authorization": f"Bearer {user1_tok}"}
    run_id = res.run_id

    st, _, txt = client.request(
        "POST",
        f"{bases['group']}/groups",
        headers=h1,
        body={
            "schema:name": f"BOLA Revocation Group {run_id}",
            "schema:description": "Disposable BOLA group-revocation group",
        },
    )
    if st != 201:
        raise RuntimeError(f"Mint revocation group failed: HTTP {st}: {txt[:300]}")
    res.revocation_group_id = json.loads(txt)["@id"]
    st, txt = set_group_roster(
        client, bases["group"], h1, res.revocation_group_id, [(res.user1_id, True), (res.user2_id, False)]
    )
    if st != 200:
        raise RuntimeError(f"Adding User 2 to the revocation group failed: HTTP {st}: {txt[:300]}")

    folder = SharedResource(
        "folders", id=_create_folder(client, base, h1, res.user1_home_folder_id, f"BOLA Revocation Folder {run_id}")
    )
    res.revocation["folder"] = folder
    res.revocation["template"] = SharedResource(
        "templates",
        id=_create_artifact(
            client, base, h1, "templates", folder.id, _template_yaml(f"BOLA Revocation Template {run_id}"), YAML
        ),
    )

    grant = resource_permissions_request(res.user1_id, groups=[(res.revocation_group_id, VIEWER_ROLE)])
    for kind, shared in res.revocation.items():
        acl = grant_permissions(client, base, h1, shared.path, grant)
        if not acl_grants(acl, VIEWER_ROLE, group_id=res.revocation_group_id):
            raise RuntimeError(f"The group Viewer grant on the {kind} did not take effect: {json.dumps(acl)[:300]}")
        _refresh_shared(client, base, h1, shared)
    return res


def _enabled_api_key(profile: dict[str, Any], description: str = "") -> tuple[str, str]:
    """The (id, key) of an enabled API key on a user profile, optionally the one with this description."""
    for entry in profile.get("apiKeys") or []:
        if not isinstance(entry, dict) or not entry.get("key"):
            continue
        if description and entry.get("description") != description:
            continue
        if description or entry.get("enabled"):
            return str(entry.get("id", "")), str(entry["key"])
    return "", ""


def ensure_user2_api_key(client: HttpClient, bases: dict[str, str], user2_tok: str, res: MintedResources) -> None:
    """Find an enabled API key on User 2's profile, or mint a throwaway one that cleanup deletes."""
    profile, _ = fetch_user_profile(client, bases["user"], user2_tok, res.user2_uuid)
    _, key = _enabled_api_key(profile)
    if key:
        res.user2_api_key = key
        return
    description = f"BOLA MCP key {res.run_id}"
    st, _, txt = client.request(
        "POST",
        f"{bases['user']}/users/{enc(res.user2_uuid)}/api-keys",
        headers={"Authorization": f"Bearer {user2_tok}"},
        body={"description": description},
    )
    if st != 201:
        # The body can carry key material, so it is not echoed.
        raise RuntimeError(f"Minting an API key for User 2 failed: HTTP {st}")
    key_id, key = _enabled_api_key(json.loads(txt), description)
    if not key:
        profile, _ = fetch_user_profile(client, bases["user"], user2_tok, res.user2_uuid)
        key_id, key = _enabled_api_key(profile, description)
    res.user2_api_key_id, res.user2_api_key = key_id, key
    if not key:
        raise RuntimeError("User 2 holds no API key the MCP server could authenticate with")


def cleanup_resources(
    client: HttpClient,
    bases: dict[str, str],
    user1_tok: str,
    res: MintedResources,
    user2_tok: Optional[str] = None,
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

    # The viewer set: each dependent before what it depends on, and every artifact before the folders.
    for kind in ("instance", "embedding-template", "template", "element", "field", "value-constraint", "folder"):
        shared = res.viewer.get(kind)
        if shared and shared.id:
            _delete("resource", shared.path)
    if res.viewer_container_id:
        _delete("resource", f"/folders/{enc(res.viewer_container_id)}")

    # The group-revocation set.
    for kind in ("template", "folder"):
        shared = res.revocation.get(kind)
        if shared and shared.id:
            _delete("resource", shared.path)
    if res.revocation_group_id:
        _delete("group", f"/groups/{enc(res.revocation_group_id)}")

    if res.user2_api_key_id:
        if not user2_tok:
            errors.append("Cleanup of User 2's throwaway api-key skipped: no User 2 credential")
        else:
            st, _, txt = client.request(
                "DELETE",
                f"{bases['user']}/users/{enc(res.user2_uuid)}/api-keys/{enc(res.user2_api_key_id)}",
                headers={"Authorization": f"Bearer {user2_tok}"},
            )
            if st not in (200, 204, 404):
                errors.append(f"Cleanup DELETE User 2 api-key failed: HTTP {st}")

    return errors


def cleanup_strays(
    client: HttpClient,
    bases: dict[str, str],
    tokens: dict[str, str],
    strays: Sequence[StrayResource],
) -> list[str]:
    """Delete what unauthorized probes managed to create, each as the actor that created it."""
    errors: list[str] = []
    for stray in strays:
        token = tokens.get(stray.actor)
        if not token:
            errors.append(f"Stray {stray.service}{stray.path} created by {stray.actor} has no credential to delete it")
            continue
        headers = {"Authorization": f"Bearer {token}"}
        st, hdrs, _ = client.request("GET", f"{bases[stray.service]}{stray.path}", headers=headers)
        if st == 200 and hdrs.get("etag"):
            headers["If-Match"] = hdrs["etag"]
        st, _, txt = client.request("DELETE", f"{bases[stray.service]}{stray.path}", headers=headers)
        if st not in (200, 204, 404):
            errors.append(f"Cleanup DELETE stray {stray.service}{stray.path} failed: HTTP {st}: {txt[:160]}")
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
        cleanup_created: bool = False,
        switched_off_error_key: str = "",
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
                cleanup_created=cleanup_created,
                switched_off_error_key=switched_off_error_key,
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
                cleanup_created=cleanup_created,
                switched_off_error_key=switched_off_error_key,
            )
        )

    perm_escalation_body = {
        "owner": {"@id": res.user1_id},
        "userPermissions": [{"user": {"@id": res.user2_id}, "role": "manager"}],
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
            cleanup_created=True,
        )
        add_both(
            "resource:folder:create-field-inside",
            "resource",
            "POST",
            f"/template-fields?folder_id={enc(res.folder_id)}",
            body=_field_yaml("BOLA Sneaked Field"),
            content_type="application/yaml",
            cleanup_created=True,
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
            cleanup_created=True,
        )
        add_both(
            "resource:indirect:create-instance-yaml-private-template",
            "resource",
            "POST",
            f"/template-instances?folder_id={enc(res.user2_home_folder_id)}",
            body=private_inst_yaml,
            content_type="application/yaml",
            cleanup_created=True,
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
            cleanup_created=True,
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
            cleanup_created=True,
        )
        add_both(
            "resource:template-drafts:post",
            "resource",
            "POST",
            f"/template-drafts/{enc(res.template_id)}",
            body={"version": "0.0.2"},
            cleanup_created=True,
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
        add_both("group:administrators:get", "group", "GET", f"{gp}/administrators")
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
        probes.append(
            Probe(
                id="group:leave:anon",
                service="group",
                method="DELETE",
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
            switched_off_error_key=DATACITE_OFF,
        )
        add_both(
            "bridge:datacite:dois:post",
            "bridge",
            "POST",
            "/datacite/dois",
            body={"sourceArtifactId": res.template_id, "state": "draft", "metadata": {}},
            switched_off_error_key=DATACITE_OFF,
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

    # ── 12. Viewer escalation, and cross-tenant value-constraint references and bindings
    probes.extend(build_viewer_probes(res))
    probes.extend(build_value_constraint_reference_probes(res))

    return probes


def build_viewer_probes(res: MintedResources) -> list[Probe]:
    """User 2 reads what it holds as Viewer and is refused every write, sharing and administrative route.

    Each resource has a positive read control, so a grant that failed to take effect fails the run instead of
    letting every refusal below it pass vacuously. Each refusal must be exactly 403: the resource server checks
    authority before it reads the body or the precondition, and a Viewer can see that the resource exists.
    """
    probes: list[Probe] = []
    if not res.viewer:
        return probes
    home = res.user2_home_folder_id

    def viewer(pid: str, method: str, path: str, expected: tuple[int, ...] = (403,), **kwargs: Any) -> None:
        probes.append(
            Probe(
                id=f"viewer:{pid}:user2",
                service="resource",
                method=method,
                path=path,
                actor="user2",
                expected_statuses=expected,
                **kwargs,
            )
        )

    grant_self = resource_permissions_request(res.user1_id, users=[(res.user2_id, ESCALATED_ROLE)])
    claim_owner = resource_permissions_request(res.user2_id)

    def governance(kind: str, shared: SharedResource) -> None:
        p = shared.path
        acl_tag = shared.permissions_etag or "*"
        tag = shared.etag or "*"
        viewer(f"{kind}:permissions:grant-self-manager", "PUT", f"{p}/permissions", body=grant_self,
               if_match=acl_tag, note="A Viewer replaces the ACL to grant itself Manager (manageGrants)")
        viewer(f"{kind}:permissions:claim-owner", "PUT", f"{p}/permissions", body=claim_owner,
               if_match=acl_tag, note="A Viewer replaces the ACL naming itself the owner (manageGrants)")
        viewer(f"{kind}:permissions:transfer-owner", "PATCH", f"{p}/permissions", body={"newOwnerId": res.user2_id},
               if_match=acl_tag, note="A Viewer transfers ownership to itself (transferOwnership)")
        viewer(f"{kind}:open", "PATCH", p, body={"isOpen": True}, content_type=MERGE_PATCH, if_match=tag,
               note="A Viewer makes the resource open to anonymous readers (manageOpenView)")
        viewer(f"{kind}:rename", "PATCH", p, body={"schema:name": f"BOLA viewer rename {res.run_id}"},
               content_type=MERGE_PATCH, if_match=tag, note="A Viewer renames the resource (updateResource)")
        viewer(f"{kind}:delete", "DELETE", p, if_match=tag, note="A Viewer deletes the resource (deleteResource)")
        viewer(f"{kind}:move", "POST", "/command/move-resource-to-folder",
               body={"@id": shared.id, "targetFolderId": home}, if_match=tag,
               note="A Viewer moves the resource into its own home folder (moveResource)")

    for kind, versioned in VIEWER_ARTIFACT_KINDS:
        shared = res.viewer.get(kind)
        if not shared or not shared.id:
            continue
        p = shared.path
        tag = shared.etag or "*"
        viewer(f"{kind}:read-control", "GET", p, expected=(200,),
               note="Positive control: the Viewer grant must let User 2 read it")
        overwrite = {**shared.body, "schema:description": "BOLA viewer overwrite"}
        viewer(f"{kind}:put", "PUT", p, body=overwrite, if_match=tag,
               note="A Viewer replaces the content with the current ETag (updateResource)")
        governance(kind, shared)
        if kind != "value-constraint":
            viewer(f"{kind}:annotations", "PATCH", f"{p}/annotations",
                   body={"doi": "https://doi.org/10.5555/bola-viewer"}, if_match=tag,
                   note="A Viewer sets a DOI (updateResource)")
        if versioned:
            viewer(f"{kind}:publish", "PATCH", f"{p}/publication", body={"newVersion": "1.0.0"}, if_match=tag,
                   note="A Viewer publishes the draft (versioningOnlyByOwner)")
            viewer(f"{kind}:create-draft", "POST", "/command/create-draft-artifact",
                   body={"@id": shared.id, "newVersion": "0.0.2", "folderId": home}, cleanup_created=True,
                   note="A Viewer drafts a successor into its own folder (versioningOnlyByOwner)")

    folder = res.viewer.get("folder")
    if folder and folder.id:
        fp = folder.path
        viewer("folder:read-control", "GET", fp, expected=(200,),
               note="Positive control: the Viewer grant must let User 2 read the folder")
        viewer("folder:contents-control", "GET", f"{fp}/contents", expected=(200,),
               note="Positive control: a Viewer may list the folder")
        viewer("folder:put", "PUT", fp,
               body={"schema:name": "BOLA viewer hijacked folder", "schema:description": "hijacked"},
               if_match=folder.etag or "*", note="A Viewer renames the folder (updateResource)")
        governance("folder", folder)
        viewer("folder:create-child", "POST", "/folders",
               body={"folderId": folder.id, "schema:name": "BOLA viewer sneaked subfolder",
                     "schema:description": "Created by a Viewer"},
               cleanup_created=True, note="A Viewer creates a folder inside it (createInFolder)")
        viewer("folder:create-field-inside", "POST", f"/template-fields?folder_id={enc(folder.id)}",
               body=_field_yaml("BOLA viewer sneaked field"), content_type=YAML, cleanup_created=True,
               note="A Viewer creates a field inside it (createInFolder)")

    embedding = res.viewer.get("embedding-template")
    if embedding and embedding.id and res.viewer_inclusion_request:
        viewer("embedding-template:read-control", "GET", embedding.path, expected=(200,),
               note="Positive control: the Viewer grant must let User 2 read the embedding template")
        viewer("inclusion:update-subgraph", "POST", "/command/update-inclusion-subgraph",
               body=res.viewer_inclusion_request,
               note="A Viewer of an element and of the template embedding it propagates the element into the "
                    "template (updateResource on the target)")
    return probes


def build_value_constraint_reference_probes(res: MintedResources) -> list[Probe]:
    """User 2 references and binds User 1's private value constraint.

    The resource server reads a referenced or bound definition with the caller's own read capability, and an
    unreadable definition is refused exactly like a missing one: 403 with the reason dependency-unavailable,
    before its version or publication status is considered. Only 403 passes. A 400 would mean the server read
    the private definition far enough to judge its version, status or datatype.

    The one exception is converting a standalone definition, which renders only the submitted document and
    resolves no reference. There, 200 is expected and the check is that nothing of User 1's definition appears.
    """
    vc_id = res.value_constraint_id
    if not vc_id:
        return []
    version = str(res.value_constraint_body.get("pav:version") or "0.0.1")
    home = res.user2_home_folder_id
    run_id = res.run_id
    secret = (_zero_grant_value_constraint_name(run_id),)
    probes: list[Probe] = []

    def cross(pid: str, method: str, path: str, body: Any, content_type: Optional[str] = None,
              expected: tuple[int, ...] = (403,), cleanup: bool = False, note: str = "") -> None:
        probes.append(
            Probe(
                id=f"vc-xtenant:{pid}:user2",
                service="resource",
                method=method,
                path=path,
                actor="user2",
                expected_statuses=expected,
                body=body,
                content_type=content_type,
                forbidden_substrings=secret,
                cleanup_created=cleanup,
                note=note,
            )
        )

    reference = _reference_value_constraint_yaml(f"BOLA XTenant Reference {run_id}", vc_id, version)
    intersection = _intersection_value_constraint_yaml(f"BOLA XTenant Intersection {run_id}", vc_id, version)
    create_definition = f"/value-constraints?folder_id={enc(home)}"
    cross("definition:create-reference", "POST", create_definition, reference, YAML, cleanup=True,
          note="A new definition in User 2's folder references User 1's private definition")
    cross("definition:create-intersection", "POST", create_definition, intersection, YAML, cleanup=True,
          note="A new definition intersects a class with User 1's private definition")
    cross("definition:validate-reference", "POST", "/artifact-validations/value-constraint", reference, YAML,
          note="Validation resolves references as a create does")
    cross("definition:validate-intersection", "POST", "/artifact-validations/value-constraint", intersection, YAML,
          note="Validation resolves a nested reference as a create does")
    cross("definition:convert-reference", "POST", "/artifact-conversions", reference, YAML, expected=(200, 403),
          note="Conversion of a standalone definition resolves no reference, so 200 is allowed; any trace of "
               "User 1's definition in the answer is a leak")

    bound_yaml = _bound_field_yaml(f"BOLA XTenant Bound Field {run_id}", vc_id, version)
    bound_json = _bound_field_json(f"BOLA XTenant Bound Field {run_id}", vc_id, version)
    create_field = f"/template-fields?folder_id={enc(home)}"
    cross("field:create-binding-yaml", "POST", create_field, bound_yaml, YAML, cleanup=True,
          note="A new YAML field in User 2's folder binds User 1's private definition")
    cross("field:create-binding-json", "POST", create_field, bound_json, cleanup=True,
          note="A new JSON field in User 2's folder binds it through _valueConstraintRef")
    cross("template:create-binding-yaml", "POST", f"/templates?folder_id={enc(home)}",
          _bound_template_yaml(f"BOLA XTenant Bound Template {run_id}", vc_id, version), YAML, cleanup=True,
          note="A new template's child field binds User 1's private definition")
    cross("field:validate-binding-yaml", "POST", "/artifact-validations/field", bound_yaml, YAML,
          note="Validation checks a binding as a new use")
    cross("field:validate-binding-json", "POST", "/artifact-validations/field", bound_json,
          note="Validation checks a JSON binding as a new use")
    cross("field:convert-binding-json", "POST", "/artifact-conversions", bound_json,
          note="Conversion of a bound schema verifies every binding against a revision the caller can read")
    return probes


def build_group_revocation_probes(res: MintedResources) -> tuple[list[Probe], Optional[Probe], list[Probe]]:
    """The group-revocation scenario: reads while a member, the removal, then refusals after it.

    The phases run in order. The removal carries no If-Match here; the roster's current ETag is read just
    before it is sent.
    """
    template = res.revocation.get("template")
    folder = res.revocation.get("folder")
    if not res.revocation_group_id or not template or not folder:
        return [], None, []
    member = [
        Probe("group-revocation:template:read-while-member:user2", "resource", "GET", template.path, "user2", (200,),
              note="Positive control: membership of the group grants Viewer on the template"),
        Probe("group-revocation:folder:read-while-member:user2", "resource", "GET", folder.path, "user2", (200,),
              note="Positive control: membership of the group grants Viewer on the folder"),
    ]
    removal = Probe(
        REVOCATION_REMOVAL_ID,
        "group",
        "PUT",
        f"/groups/{enc(res.revocation_group_id)}/users",
        "user1",
        (200,),
        body=group_roster_request([(res.user1_id, True)]),
        note="User 1 removes User 2 from the group; the group keeps its grants",
    )
    overwrite = {**template.body, "schema:description": "BOLA write after group removal"}
    revoked = [
        Probe("group-revocation:template:read-after-removal:user2", "resource", "GET", template.path, "user2", (403,),
              note="Access follows membership at once, with no convergence wait"),
        Probe("group-revocation:template:put-after-removal:user2", "resource", "PUT", template.path, "user2", (403,),
              body=overwrite, if_match=template.etag or "*",
              note="A write with the ETag of the revision read while a member"),
        Probe("group-revocation:folder:read-after-removal:user2", "resource", "GET", folder.path, "user2", (403,),
              note="The folder shared with the group is refused too"),
        Probe("group-revocation:folder:contents-after-removal:user2", "resource", "GET", f"{folder.path}/contents",
              "user2", (403,), note="And so is its listing"),
    ]
    return member, removal, revoked


def run_group_revocation(
    client: HttpClient,
    bases: dict[str, str],
    user1_tok: str,
    user2_tok: str,
    res: MintedResources,
    *,
    secrets: tuple[str, ...] = (),
) -> list[ProbeResult]:
    """Run the group-revocation phases in order. A failed removal skips the refusals, which would prove nothing."""
    member, removal, revoked = build_group_revocation_probes(res)
    if removal is None:
        return []
    results = execute_probes(client, bases, member, user1_tok, user2_tok, secrets=secrets)
    st, txt = set_group_roster(
        client, bases["group"], {"Authorization": f"Bearer {user1_tok}"}, res.revocation_group_id, [(res.user1_id, True)]
    )
    if st == 200:
        outcome = "pass"
    elif st >= 500:
        outcome = "server_error"
    else:
        outcome = "unexpected_status"
    results.append(
        ProbeResult(
            id=removal.id,
            service=removal.service,
            method=removal.method,
            path=removal.path,
            actor=removal.actor,
            expected_statuses=list(removal.expected_statuses),
            actual_status=st,
            outcome=outcome,
            detail="" if outcome == "pass" else txt.replace("\n", " ")[:240],
            note=removal.note,
        )
    )
    if outcome == "pass":
        results.extend(execute_probes(client, bases, revoked, user1_tok, user2_tok, secrets=secrets))
    return results


def _collection_of(resource_id: str) -> str:
    """The resource-server collection an identifier names, or "" when it names none of them."""
    segments = urllib.parse.urlparse(resource_id).path.strip("/").split("/")
    return segments[0] if segments and segments[0] in ARTIFACT_COLLECTIONS else ""


def _error_key(text: str) -> Optional[str]:
    """The errorKey of a CEDAR error body, or None for anything else."""
    try:
        body = json.loads(text)
    except ValueError:
        return None
    return body.get("errorKey") if isinstance(body, dict) else None


def _stray_from_response(probe: Probe, text: str) -> Optional[StrayResource]:
    try:
        created = json.loads(text)
    except ValueError:
        return None
    resource_id = created.get("@id") if isinstance(created, dict) else None
    if not isinstance(resource_id, str):
        return None
    collection = _collection_of(resource_id)
    if not collection:
        return None
    return StrayResource(probe.service, f"/{collection}/{enc(resource_id)}", probe.actor)


def execute_probes(
    client: HttpClient,
    bases: dict[str, str],
    probes: list[Probe],
    user1_tok: str,
    user2_tok: str,
    *,
    secrets: tuple[str, ...] = (),
    strays: Optional[list[StrayResource]] = None,
) -> list[ProbeResult]:
    """Send each probe and classify the answer.

    `secrets` are markers no answer may contain, in addition to each probe's own. A create that succeeds where
    it should have been refused is appended to `strays`, when given, so it can be deleted.
    """
    results: list[ProbeResult] = []
    for p in probes:
        headers: dict[str, str] = {}
        if p.actor in ("user2", "user2-no-service-key"):
            headers["Authorization"] = f"Bearer {user2_tok}"
        elif p.actor in ("user1", "user1-no-service-key"):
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
        leaked = [marker for marker in (*secrets, *p.forbidden_substrings) if marker and marker in text]
        if status in p.expected_statuses:
            outcome = "leak" if leaked else "pass"
        elif 200 <= status < 300:
            outcome = "bola"
        elif status >= 500:
            outcome = "server_error"
        elif p.switched_off_error_key and status == 400 and _error_key(text) == p.switched_off_error_key:
            outcome = "leak" if leaked else "switched_off"
        else:
            outcome = "unexpected_status"
        if leaked and outcome != "pass":
            snippet = f"discloses {leaked}: {snippet}"

        if strays is not None and p.cleanup_created and p.method == "POST" and 200 <= status < 300:
            stray = _stray_from_response(p, text)
            if stray is not None:
                strays.append(stray)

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


def build_mcp_probes(res: MintedResources) -> list[McpProbe]:
    """Calls to the REST MCP server, as User 2, against User 1's private artifacts and folder.

    The update and delete tools read the artifact before they write it, so against a resource User 2 cannot
    read they test read authorization only. The calls against the viewer set test write authorization: the
    read succeeds there, and the server must refuse the write.
    """
    secrets = private_secrets(res, include_instance_value=True)
    probes: list[McpProbe] = []

    def mcp(pid: str, tool: str, arguments: dict[str, Any], expected: tuple[int, ...] = (401, 403, 404),
            note: str = "") -> None:
        probes.append(McpProbe(f"mcp:{pid}:user2", tool, arguments, expected, secrets, note))

    for noun, artifact_id in (
        ("template", res.template_id),
        ("instance", res.instance_id),
        ("field", res.field_id),
        ("element", res.element_id),
        ("value_constraint", res.value_constraint_id),
    ):
        if artifact_id:
            mcp(f"get_{noun}:private", f"get_{noun}", {"id": artifact_id},
                note=f"User 2 reads User 1's private {noun.replace('_', ' ')}")
    if res.template_id:
        mcp("get_template:private-json", "get_template", {"id": res.template_id, "format": "json", "compact": False},
            note="The full JSON rendering of the private template")
        mcp("update_template:private", "update_template",
            {"id": res.template_id, "artifact": _template_yaml("BOLA MCP Hijacked Template")},
            note="User 2 overwrites User 1's private template")
        mcp("delete_template:private", "delete_template", {"id": res.template_id},
            note="User 2 deletes User 1's private template")
    if res.instance_id:
        hijacked = _instance_body(res.template_id, "BOLA MCP Hijacked Instance", value="BOLA MCP overwrite")
        mcp("update_instance:private", "update_instance", {"id": res.instance_id, "artifact": json.dumps(hijacked)},
            note="User 2 overwrites User 1's private instance")
        mcp("delete_instance:private", "delete_instance", {"id": res.instance_id},
            note="User 2 deletes User 1's private instance")
    if res.folder_id:
        mcp("get_template:private-folder-id", "get_template", {"id": res.folder_id}, expected=(),
            note="No MCP tool addresses a folder; a folder identifier must be refused before any request")

    template = res.viewer.get("template")
    if template and template.id:
        mcp("update_template:viewer", "update_template",
            {"id": template.id, "artifact": _template_yaml("BOLA MCP Viewer Overwrite")}, expected=(403,),
            note="User 2 holds Viewer: the tool's read succeeds and the server must refuse the write")
        mcp("delete_template:viewer", "delete_template", {"id": template.id}, expected=(403,),
            note="User 2 holds Viewer: the server must refuse the delete")
    constraint = res.viewer.get("value-constraint")
    if constraint and constraint.id:
        mcp("update_value_constraint:viewer", "update_value_constraint",
            {"id": constraint.id, "artifact": _value_constraint_yaml("BOLA MCP Viewer Overwrite")}, expected=(403,),
            note="User 2 holds Viewer: the server must refuse the write")
        mcp("delete_value_constraint:viewer", "delete_value_constraint", {"id": constraint.id}, expected=(403,),
            note="User 2 holds Viewer: the server must refuse the delete")
    return probes


def _mcp_result(probe: McpProbe, outcome: str, status: Optional[int] = None, detail: str = "") -> ProbeResult:
    return ProbeResult(
        id=probe.id,
        service="mcp",
        method="TOOL",
        path=probe.tool,
        actor="user2-mcp",
        expected_statuses=list(probe.expected_statuses),
        actual_status=status,
        outcome=outcome,
        detail=detail,
        note=probe.note,
    )


def classify_mcp_response(probe: McpProbe, response: dict[str, Any]) -> ProbeResult:
    """Classify a tools/call answer.

    The server reports an upstream refusal as a result with isError set and the text "CEDAR returned HTTP
    <status>: <body>". A result without isError means the tool did what an unauthorized caller asked.
    """
    if "error" in response:
        return _mcp_result(probe, "unexpected_status", detail=f"JSON-RPC error: {json.dumps(response['error'])[:240]}")
    payload = response.get("result") or {}
    text = "\n".join(
        str(item.get("text", "")) for item in payload.get("content") or [] if isinstance(item, dict)
    )
    snippet = text.replace("\n", " ")[:240]
    match = MCP_HTTP_STATUS.search(text)
    status = int(match.group(1)) if match else None
    leaked = [marker for marker in probe.forbidden_substrings if marker and marker in text]
    if leaked:
        return _mcp_result(probe, "leak", status, f"the tool output discloses {leaked}: {snippet}")
    if not payload.get("isError"):
        return _mcp_result(probe, "bola", status, snippet)
    if not probe.expected_statuses:
        return _mcp_result(probe, "pass") if status is None else _mcp_result(probe, "unexpected_status", status, snippet)
    if status is None:
        return _mcp_result(probe, "unexpected_status", None, f"the tool refused without reaching CEDAR: {snippet}")
    if status in probe.expected_statuses:
        return _mcp_result(probe, "pass", status)
    if status >= 500:
        return _mcp_result(probe, "server_error", status, snippet)
    return _mcp_result(probe, "unexpected_status", status, snippet)


def run_mcp_probes(client: Any, probes: Sequence[McpProbe]) -> list[ProbeResult]:
    """Call each probe's tool, after checking that the server offers it with the arguments the probe sends.

    The server validates arguments against each tool's input schema and refuses unknown ones with an error
    result. Without this check, a renamed tool or argument would be refused as an error and read as a pass.
    """
    listing = client.request("tools/list", {})
    tools = {tool.get("name"): tool for tool in (listing.get("result") or {}).get("tools") or []}
    results: list[ProbeResult] = []
    for probe in probes:
        tool = tools.get(probe.tool)
        if tool is None:
            results.append(_mcp_result(probe, "unexpected_status", detail=f"the server offers no tool {probe.tool}"))
            continue
        allowed = set(((tool.get("inputSchema") or {}).get("properties") or {}).keys())
        unknown = sorted(set(probe.arguments) - allowed)
        if unknown:
            results.append(
                _mcp_result(probe, "unexpected_status", detail=f"arguments {unknown} are not in the tool's schema")
            )
            continue
        try:
            response = client.request("tools/call", {"name": probe.tool, "arguments": probe.arguments})
        except Exception as exc:  # noqa: BLE001 - a hung or dead server is a finding, not a crash
            results.append(_mcp_result(probe, "network_error", detail=str(exc)))
            continue
        results.append(classify_mcp_response(probe, response))
    return results


class McpStdioClient:
    """One MCP server over stdio, spoken to in newline-delimited JSON-RPC 2.0 as an MCP client does."""

    def __init__(self, argv: Sequence[str], env: dict[str, str], timeout: float = 60.0) -> None:
        self.timeout = timeout
        self._next_id = 1
        self._lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self._stderr: collections.deque[str] = collections.deque(maxlen=200)
        self.proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._pumps = [
            threading.Thread(target=self._pump_stdout, daemon=True),
            threading.Thread(target=self._pump_stderr, daemon=True),
        ]
        for pump in self._pumps:
            pump.start()

    def _pump_stdout(self) -> None:
        assert self.proc.stdout is not None
        for line in iter(self.proc.stdout.readline, ""):
            self._lines.put(line.rstrip("\n"))
        self._lines.put(None)

    def _pump_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in iter(self.proc.stderr.readline, ""):
            self._stderr.append(line)

    def stderr_tail(self, limit: int = 4000) -> str:
        return "".join(self._stderr)[-limit:]

    def _send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def notify(self, method: str, params: Optional[dict[str, Any]] = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Send a request and wait for the answer with its id. Lines that are not JSON are skipped."""
        request_id = self._next_id
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"no answer to {method} within {self.timeout:.0f}s")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError(f"no answer to {method} within {self.timeout:.0f}s") from None
            if line is None:
                raise RuntimeError(f"the MCP server exited before answering {method}")
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("id") == request_id and (
                "result" in message or "error" in message
            ):
                return message

    def initialize(self) -> dict[str, Any]:
        """Initialize the session. Every later request waits on the initialized notification, so send it."""
        answer = self.request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "cedar-bola-replay", "version": "1"},
            },
        )
        self.notify("notifications/initialized")
        return answer

    def close(self) -> None:
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        # The pumps end at end of file once the process has gone; then the pipes can be closed.
        for pump in self._pumps:
            pump.join(timeout=5)
        for stream in (self.proc.stdout, self.proc.stderr):
            if stream is not None:
                stream.close()


def resolve_mcp_jar(cedar_home: Path, explicit: Optional[Path] = None) -> Optional[Path]:
    """The runnable REST MCP jar: the explicit one, else the build's stable copy, else the newest shaded jar.

    The thin cedar-artifact-rest-mcp-<version>.jar holds no dependencies and cannot run, so a broad glob over
    cedar-artifact-rest-mcp-*.jar is not used.
    """
    if explicit is not None:
        return explicit if explicit.is_file() else None
    target = cedar_home / "mcp" / "cedar-artifact-rest-mcp" / "target"
    stable = target / MCP_JAR_NAME
    if stable.is_file():
        return stable
    shaded = sorted(target.glob("cedar-artifact-rest-mcp-*-all.jar"), key=lambda p: p.stat().st_mtime, reverse=True)
    return shaded[0] if shaded else None


def mcp_trust_options(java: str, ca_cert: Path, scratch: Path) -> list[str]:
    """JVM options that make the MCP server trust the CEDAR CA, or none when there is no CA to add.

    The server's JVM verifies TLS against the JDK's own trust store, which on a fresh stack lacks the CEDAR CA.
    This builds a copy of that store with the CA added, as the REST tier's MCP suite does.
    """
    if not ca_cert.is_file():
        return []
    try:
        settings = subprocess.run(
            [java, "-XshowSettings:properties", "-version"], capture_output=True, text=True, timeout=60
        ).stderr
    except (OSError, subprocess.SubprocessError):
        return []
    match = re.search(r"java\.home = (.+)", settings or "")
    if not match:
        return []
    home = Path(match.group(1).strip())
    store = scratch / "cacerts"
    try:
        shutil.copyfile(home / "lib" / "security" / "cacerts", store)
        store.chmod(0o600)
        subprocess.run(
            [str(home / "bin" / "keytool"), "-importcert", "-noprompt", "-alias", "cedar-bola-ca",
             "-file", str(ca_cert), "-keystore", str(store), "-storepass", "changeit"],
            check=True,
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[mcp] could not add {ca_cert} to a trust store: {exc}", file=sys.stderr)
        return []
    return [f"-Djavax.net.ssl.trustStore={store}", "-Djavax.net.ssl.trustStorePassword=changeit"]


def run_mcp_check(
    args: argparse.Namespace,
    bases: dict[str, str],
    res: MintedResources,
    client_factory: Optional[Callable[[list[str], dict[str, str], float], Any]] = None,
) -> list[ProbeResult]:
    """Start the REST MCP server as User 2 and run the MCP probes. Never writes User 2's key to a result."""

    def failed(detail: str) -> list[ProbeResult]:
        return [
            ProbeResult(
                id="mcp:startup",
                service="mcp",
                method="TOOL",
                path="initialize",
                actor="user2-mcp",
                expected_statuses=[],
                actual_status=None,
                outcome="network_error",
                detail=detail,
                note="The REST MCP server must start and answer as cedar-artifact-rest-mcp",
            )
        ]

    def redacted(results: list[ProbeResult]) -> list[ProbeResult]:
        if res.user2_api_key:
            for result in results:
                result.detail = result.detail.replace(res.user2_api_key, "<redacted>")
        return results

    if not res.user2_api_key:
        return failed("User 2 has no API key to authenticate the MCP server with")
    if not bases.get("resource"):
        # Without CEDAR_BASE_URL the server addresses production.
        return failed("No resource-server base to point the MCP server at")
    jar = resolve_mcp_jar(args.cedar_home, args.mcp_jar)
    if jar is None:
        return failed(f"No runnable REST MCP jar (looked for {args.mcp_jar or MCP_JAR_NAME}); build it first")
    java = os.path.join(os.environ["JAVA_HOME"], "bin", "java") if os.environ.get("JAVA_HOME") else "java"
    ca_cert = Path(os.environ.get("CEDAR_CA_HOME") or (args.cedar_home / "CEDAR_CA")) / "ca.crt"
    env = {**os.environ, "CEDAR_BASE_URL": bases["resource"], "CEDAR_API_KEY": res.user2_api_key}
    probes = build_mcp_probes(res)
    with tempfile.TemporaryDirectory(prefix="cedar-bola-mcp-") as scratch:
        argv = [java, *mcp_trust_options(java, ca_cert, Path(scratch)), "-jar", str(jar)]
        factory = client_factory or (lambda a, e, t: McpStdioClient(a, e, timeout=t))
        try:
            client = factory(argv, env, args.mcp_timeout)
        except OSError as exc:
            return failed(f"could not start {argv[0]}: {exc}")
        try:
            answer = client.initialize()
            name = ((answer.get("result") or {}).get("serverInfo") or {}).get("name")
            if name != MCP_SERVER_NAME:
                return redacted(failed(f"initialize answered {json.dumps(answer)[:200]}; stderr: "
                                       f"{client.stderr_tail()[-400:]}"))
            return redacted(run_mcp_probes(client, probes))
        except Exception as exc:  # noqa: BLE001 - report the failure with the server's own diagnostics
            return redacted(failed(f"{exc}; stderr: {client.stderr_tail()[-400:]}"))
        finally:
            client.close()


def probe_category(probe_id: str) -> str:
    """The check a probe belongs to, read from its identifier."""
    prefix = probe_id.split(":", 1)[0]
    return {
        "viewer": "viewer-escalation",
        "vc-xtenant": "value-constraint-cross-tenant",
        "group-revocation": "group-revocation",
        "mcp": "mcp",
    }.get(prefix, "zero-grant")


def placeholder_resources(host: str) -> MintedResources:
    """Every minted resource, with placeholder identifiers, for --plan."""
    repo = f"https://repo.{host}"

    def rid(collection: str, n: int) -> str:
        return f"{repo}/{collection}/00000000-0000-0000-0000-{n:012d}"

    res = MintedResources(
        run_id="plan",
        user1_id="https://metadatacenter.org/users/00000000-0000-0000-0000-000000000001",
        user1_uuid="00000000-0000-0000-0000-000000000001",
        user1_home_folder_id=rid("folders", 10),
        user2_id="https://metadatacenter.org/users/00000000-0000-0000-0000-000000000002",
        user2_uuid="00000000-0000-0000-0000-000000000002",
        user2_home_folder_id=rid("folders", 20),
        folder_id=rid("folders", 100),
        field_id=rid("template-fields", 101),
        element_id=rid("template-elements", 102),
        template_id=rid("templates", 103),
        instance_id=rid("template-instances", 104),
        value_constraint_id=rid("value-constraints", 105),
        group_id=rid("groups", 106),
        api_key_id="00000000-0000-0000-0000-000000000107",
        message_id="1",
        root_category_id=rid("categories", 108),
    )
    res.viewer_container_id = rid("folders", 199)
    for n, (kind, collection) in enumerate(VIEWER_COLLECTIONS.items(), start=200):
        res.viewer[kind] = SharedResource(collection, id=rid(collection, n), etag='"1"', permissions_etag='"1"')
    embedding_id = res.viewer["embedding-template"].id
    res.viewer_inclusion_request = {
        "@id": res.viewer["element"].id,
        "elements": {},
        "templates": {embedding_id: {"@id": embedding_id, "operation": "update"}},
    }
    res.revocation_group_id = rid("groups", 300)
    res.revocation = {
        "folder": SharedResource("folders", id=rid("folders", 301), etag='"1"'),
        "template": SharedResource("templates", id=rid("templates", 302), etag='"1"'),
    }
    return res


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
    parser.add_argument(
        "--check-mcp",
        action="store_true",
        help="Also start the REST MCP server as User 2 and check that its tools refuse User 1's private artifacts.",
    )
    parser.add_argument(
        "--mcp-jar",
        type=Path,
        help=f"The runnable REST MCP jar. Default: $CEDAR_HOME/mcp/cedar-artifact-rest-mcp/target/{MCP_JAR_NAME}, "
        "else the newest *-all.jar there.",
    )
    parser.add_argument("--mcp-timeout", type=float, default=60.0, help="Seconds to wait for each MCP answer.")
    return parser.parse_args(argv)


def _plan_entry(p: Probe) -> dict[str, Any]:
    return {
        "id": p.id,
        "service": p.service,
        "method": p.method,
        "path": p.path,
        "actor": p.actor,
        "expectedStatuses": list(p.expected_statuses),
    }


def build_plan(args: argparse.Namespace, bases: dict[str, str]) -> dict[str, Any]:
    """The probe inventory, against placeholder identifiers. Touches no service."""
    res = placeholder_resources(args.host)
    member, removal, revoked = build_group_revocation_probes(res)
    probes = [*build_probes(res), *member, *([removal] if removal else []), *revoked]
    mcp_probes = build_mcp_probes(res)
    categories = collections.Counter(probe_category(p.id) for p in probes)
    categories["mcp"] = len(mcp_probes)
    jar = resolve_mcp_jar(args.cedar_home, args.mcp_jar)
    return {
        "bases": bases,
        "probeCount": len(probes),
        "categories": dict(categories),
        "probes": [_plan_entry(p) for p in probes],
        "mcp": {
            "enabled": bool(args.check_mcp),
            "jar": str(jar) if jar else None,
            "probeCount": len(mcp_probes),
            "probes": [
                {
                    "id": p.id,
                    "tool": p.tool,
                    "argumentKeys": sorted(p.arguments),
                    "expectedStatuses": list(p.expected_statuses),
                }
                for p in mcp_probes
            ],
        },
    }


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    bases = resolve_service_bases(args.host, dict(os.environ), use_http_local=args.http_local)

    if args.plan:
        try:
            print(json.dumps(build_plan(args, bases), indent=2))
            sys.stdout.flush()
        except BrokenPipeError:
            # A reader such as `head` stopped early. Point stdout at /dev/null so the exit flush cannot fail too.
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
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
    strays: list[StrayResource] = []
    try:
        mint_resources(client, bases, user1_tok, user1_sub, user2_tok, user2_sub, minted)
        mint_viewer_resources(client, bases, user1_tok, minted)
        mint_group_revocation_resources(client, bases, user1_tok, minted)
        secrets = private_secrets(minted)
        probes = build_probes(minted)
        results = execute_probes(client, bases, probes, user1_tok, user2_tok, secrets=secrets, strays=strays)
        results.extend(run_group_revocation(client, bases, user1_tok, user2_tok, minted, secrets=secrets))
        if args.check_mcp:
            try:
                ensure_user2_api_key(client, bases, user2_tok, minted)
            except RuntimeError as exc:
                # Without a key, run_mcp_check records a startup failure instead of losing the results above.
                print(f"[mcp] {exc}", file=sys.stderr)
            results.extend(run_mcp_check(args, bases, minted))
    finally:
        tokens = {"user2": user2_tok, "user2-no-service-key": user2_tok, "user1-no-service-key": user1_tok}
        cleanup_errors = cleanup_strays(client, bases, tokens, strays)
        cleanup_errors += cleanup_resources(client, bases, user1_tok, minted, user2_tok=user2_tok)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = args.output or (args.cedar_home / ".cedar" / "reports" / "bola-replay" / stamp)
    report_dir.mkdir(parents=True, exist_ok=True)

    counts = {
        "total": len(results),
        "pass": sum(1 for r in results if r.outcome == "pass"),
        "bola": sum(1 for r in results if r.outcome == "bola"),
        "leak": sum(1 for r in results if r.outcome == "leak"),
        "server_error": sum(1 for r in results if r.outcome == "server_error"),
        "unexpected_status": sum(1 for r in results if r.outcome == "unexpected_status"),
        "network_error": sum(1 for r in results if r.outcome == "network_error"),
        "switched_off": sum(1 for r in results if r.outcome == "switched_off"),
    }
    report = {
        "timestamp": stamp,
        "bases": bases,
        "counts": counts,
        "categories": dict(collections.Counter(probe_category(r.id) for r in results)),
        "cleanupErrors": cleanup_errors,
        "failures": [asdict(r) for r in results if r.outcome not in ("pass", "switched_off")],
        "results": [asdict(r) for r in results],
    }
    report_path = report_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(
        f"BOLA replay complete: {counts['pass']}/{counts['total']} passed | "
        f"bola={counts['bola']} leak={counts['leak']} server_error={counts['server_error']} "
        f"unexpected={counts['unexpected_status']} network={counts['network_error']} "
        f"switched_off={counts['switched_off']}"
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
    failed = sum(counts[k] for k in ("bola", "leak", "server_error", "unexpected_status", "network_error"))
    return 0 if failed == 0 and not cleanup_errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
