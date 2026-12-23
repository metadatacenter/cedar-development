#!/usr/bin/env python3
"""Concurrent ETag / optimistic-locking and publish-race stress harness for CEDAR.

Verifies two properties across every conditional-write resource surface in CEDAR:

  1. Precondition enforcement: writes without If-Match are refused with 428, and writes with a
     stale If-Match are refused with 412 (never 2xx, never 5xx).
  2. Concurrency and atomicity under barrier-synchronized races:
       - N concurrent PUTs carrying the exact same valid ETag across folders, fields, elements,
         templates, instances, value constraints, template permissions, groups, and group members:
         exactly 1 succeeds (200), all N-1 others fail with 412, zero 5xx, and the stored document
         and ETag match the single winning write (no lost update, no torn state).
       - Concurrent PATCH /*/publication vs PUT edits carrying the same draft ETag: zero 5xx,
         at most one writer wins; when publication wins, the published artifact retains the exact
         pre-race body and refuses subsequent PUTs even with the new ETag.
       - Concurrent double-publish (N threads racing PATCH /*/publication with the same ETag):
         exactly 1 succeeds (200), zero 5xx.
       - Concurrent DELETE vs PUT (same ETag): zero 5xx and consistent final existence state.

All disposable resources are minted under User 1 and removed in a finally block.
"""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import ssl
import sys
import threading
from typing import Any, Callable, Optional
import urllib.error
import urllib.parse
import urllib.request
import uuid


DEFAULT_HOST = "metadatacenter.orgx"
DEFAULT_CONCURRENCY = 8
YAML = "application/yaml"
STALE_ETAG = '"999999999"'


@dataclass
class ScenarioResult:
    id: str
    category: str  # "precondition", "put_race", "publish_vs_edit", "double_publish", "delete_vs_put"
    service: str
    target: str
    outcome: str  # "pass", "fail", "server_error", "network_error"
    statuses: list[int] = field(default_factory=list)
    detail: str = ""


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


def resolve_bases(host: str, env: dict[str, str], http_local: bool = False) -> dict[str, str]:
    defaults = {
        "resource": (9007, "CEDAR_RESOURCE_BASE"),
        "user": (9005, "CEDAR_USER_BASE"),
        "group": (9009, "CEDAR_GROUP_BASE"),
    }
    bases: dict[str, str] = {}
    for svc, (port, env_var) in defaults.items():
        if env.get(env_var):
            bases[svc] = env[env_var].rstrip("/")
        elif http_local:
            bases[svc] = f"http://127.0.0.1:{port}"
        else:
            bases[svc] = f"https://{svc}.{host}"
    return bases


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
        "POST", url, body=form, content_type="application/x-www-form-urlencoded"
    )
    if status != 200:
        raise RuntimeError(f"Keycloak token failed for {username}: HTTP {status} {text[:200]}")
    tok = json.loads(text)["access_token"]
    payload_b64 = tok.split(".")[1]
    payload_b64 += "=" * (-len(payload_b64) % 4)
    sub = json.loads(base64.urlsafe_b64decode(payload_b64))["sub"]
    return tok, sub


def fetch_user_profile(client: HttpClient, user_base: str, token: str, sub: str) -> dict[str, Any]:
    url = f"{user_base}/users/{urllib.parse.quote(sub, safe='')}"
    status, _headers, text = client.request("GET", url, headers={"Authorization": f"Bearer {token}"})
    if status != 200:
        raise RuntimeError(f"GET user profile failed: HTTP {status} {text[:200]}")
    return json.loads(text)


def quote_id(rid: str) -> str:
    return urllib.parse.quote(rid, safe="")


def etag_revision(etag: str) -> str:
    """Extract the base revision from a CEDAR strong ETag (e.g. '\"2-resource-record--gzip\"' -> '2')."""
    token = etag.strip()
    if token.startswith("W/"):
        token = token[2:].strip()
    if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
        token = token[1:-1]
    return token.split("-", 1)[0]


def _field_yaml(name: str) -> str:
    return f"type: text-field\nname: {name}\ndescription: Disposable ETag race field\n"


def _element_yaml(name: str) -> str:
    return (
        "type: element\n"
        f"name: {name}\n"
        "description: Disposable ETag race element\n"
        "children:\n"
        "  - key: note\n"
        "    type: text-field\n"
        "    name: Note\n"
    )


def _template_yaml(name: str) -> str:
    return (
        "type: template\n"
        f"name: {name}\n"
        "description: Disposable ETag race template\n"
        "children:\n"
        "  - key: title\n"
        "    type: text-field\n"
        "    name: Title\n"
    )


def _vc_yaml(name: str) -> str:
    return (
        "type: value-constraint\n"
        f"name: {name}\n"
        "description: Disposable ETag race value constraint\n"
        "datatype: xsd:string\n"
        "minLength: 2\n"
        "maxLength: 64\n"
    )


def _title_property_iri(template_body: dict[str, Any]) -> str:
    return (
        template_body.get("properties", {})
        .get("@context", {})
        .get("properties", {})
        .get("title", {})
        .get("enum", ["https://schema.metadatacenter.org/properties/etag-title"])[0]
    )


def _instance_body(template_id: str, title_iri: str, name: str, value: str) -> dict[str, Any]:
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
            "title": title_iri,
        },
        "title": {"@value": value},
        "schema:isBasedOn": template_id,
        "schema:name": name,
        "schema:description": "Disposable ETag race instance",
        "pav:createdOn": None,
        "pav:createdBy": None,
        "pav:lastUpdatedOn": None,
        "oslc:modifiedBy": None,
        "@id": None,
    }


def run_barrier_race(
    tasks: list[Callable[[], tuple[int, dict[str, str], str]]],
    delays: Optional[list[float]] = None,
) -> list[tuple[int, dict[str, str], str]]:
    """Release every callable simultaneously using a threading.Barrier (with optional per-task stagger)."""
    n = len(tasks)
    barrier = threading.Barrier(n, timeout=30.0)

    def _run(idx: int, fn: Callable[[], tuple[int, dict[str, str], str]]) -> tuple[int, dict[str, str], str]:
        barrier.wait()
        if delays and delays[idx] > 0:
            threading.Event().wait(delays[idx])
        return fn()

    with ThreadPoolExecutor(max_workers=n) as pool:
        futures = [pool.submit(_run, i, fn) for i, fn in enumerate(tasks)]
        return [f.result() for f in futures]


def evaluate_put_race(
    scenario_id: str,
    service: str,
    target: str,
    initial_etag: str,
    responses: list[tuple[int, dict[str, str], str]],
    verify_final: Callable[[int, str], tuple[bool, str]],
) -> ScenarioResult:
    """Assert exactly one 200, all others 412, zero 5xx, new ETag, and consistent stored state."""
    statuses = [r[0] for r in responses]
    if any(s >= 500 for s in statuses):
        bad = [(i, r[0], r[2][:160]) for i, r in enumerate(responses) if r[0] >= 500]
        return ScenarioResult(scenario_id, "put_race", service, target, "server_error", statuses, f"5xx during race: {bad}")

    winners = [(i, r) for i, r in enumerate(responses) if r[0] == 200]
    losers_412 = [i for i, r in enumerate(responses) if r[0] == 412]
    others = [(i, r[0], r[2][:140]) for i, r in enumerate(responses) if r[0] not in (200, 412)]

    if len(winners) != 1 or len(losers_412) != len(responses) - 1 or others:
        return ScenarioResult(
            scenario_id,
            "put_race",
            service,
            target,
            "fail",
            statuses,
            f"expected 1x200 and {len(responses) - 1}x412; got winners={len(winners)}, 412s={len(losers_412)}, other={others}",
        )

    winner_idx, (_st, win_headers, _win_body) = winners[0]
    win_etag = win_headers.get("etag", "")
    if win_etag and initial_etag and etag_revision(win_etag) == etag_revision(initial_etag):
        return ScenarioResult(
            scenario_id,
            "put_race",
            service,
            target,
            "fail",
            statuses,
            f"winning ETag revision did not advance from {initial_etag} (got {win_etag})",
        )

    ok, detail = verify_final(winner_idx, win_etag)
    return ScenarioResult(
        scenario_id,
        "put_race",
        service,
        target,
        "pass" if ok else "fail",
        statuses,
        detail or f"winner=worker-{winner_idx} etag={win_etag or '<none>'}",
    )


def evaluate_precondition_pair(
    scenario_id: str,
    service: str,
    target: str,
    missing_resp: tuple[int, dict[str, str], str],
    stale_resp: tuple[int, dict[str, str], str],
) -> ScenarioResult:
    statuses = [missing_resp[0], stale_resp[0]]
    if any(s >= 500 for s in statuses):
        return ScenarioResult(
            scenario_id,
            "precondition",
            service,
            target,
            "server_error",
            statuses,
            f"5xx: missing={missing_resp[0]} ({missing_resp[2][:120]}), stale={stale_resp[0]} ({stale_resp[2][:120]})",
        )
    if missing_resp[0] != 428 or stale_resp[0] != 412:
        return ScenarioResult(
            scenario_id,
            "precondition",
            service,
            target,
            "fail",
            statuses,
            f"expected [428, 412], got {statuses} (missing={missing_resp[2][:100]}, stale={stale_resp[2][:100]})",
        )
    return ScenarioResult(scenario_id, "precondition", service, target, "pass", statuses, "428 without If-Match; 412 on stale If-Match")


def evaluate_publish_vs_edit(
    scenario_id: str,
    target: str,
    draft_name: str,
    publish_resp: tuple[int, dict[str, str], str],
    edit_resps: list[tuple[int, dict[str, str], str]],
    final_body: dict[str, Any],
    post_publish_put_status: Optional[int],
) -> ScenarioResult:
    statuses = [publish_resp[0], *[r[0] for r in edit_resps]]
    if any(s >= 500 for s in statuses) or (post_publish_put_status is not None and post_publish_put_status >= 500):
        return ScenarioResult(
            scenario_id,
            "publish_vs_edit",
            "resource",
            target,
            "server_error",
            statuses,
            f"5xx in publish-vs-edit race (post_publish_put={post_publish_put_status})",
        )

    pub_won = publish_resp[0] == 200
    edit_winners = [i for i, r in enumerate(edit_resps) if r[0] == 200]
    if pub_won and edit_winners:
        return ScenarioResult(
            scenario_id,
            "publish_vs_edit",
            "resource",
            target,
            "fail",
            statuses,
            f"BOTH publish and edit(s) {edit_winners} succeeded on the same draft ETag",
        )
    if not pub_won and len(edit_winners) != 1:
        return ScenarioResult(
            scenario_id,
            "publish_vs_edit",
            "resource",
            target,
            "fail",
            statuses,
            f"expected exactly 1 winner across publish+edits; got publish={publish_resp[0]}, edit_winners={edit_winners}",
        )

    if pub_won:
        bad_edits = [r[0] for r in edit_resps if r[0] not in (400, 412)]
        if bad_edits:
            return ScenarioResult(scenario_id, "publish_vs_edit", "resource", target, "fail", statuses, f"unexpected losing edit statuses: {bad_edits}")
        if final_body.get("bibo:status") != "bibo:published":
            return ScenarioResult(scenario_id, "publish_vs_edit", "resource", target, "fail", statuses, f"publish won but stored status is {final_body.get('bibo:status')}")
        if final_body.get("schema:name") != draft_name:
            return ScenarioResult(scenario_id, "publish_vs_edit", "resource", target, "fail", statuses, f"published body was mutated: expected {draft_name!r}, got {final_body.get('schema:name')!r}")
        if post_publish_put_status != 400:
            return ScenarioResult(scenario_id, "publish_vs_edit", "resource", target, "fail", statuses, f"post-publish PUT with new ETag returned {post_publish_put_status} instead of 400")
        return ScenarioResult(scenario_id, "publish_vs_edit", "resource", target, "pass", statuses, "publish won; draft body preserved; post-publish PUT refused (400)")

    # An editor won.
    if publish_resp[0] != 412:
        return ScenarioResult(scenario_id, "publish_vs_edit", "resource", target, "fail", statuses, f"edit won but losing publish returned {publish_resp[0]} instead of 412")
    bad_edits = [r[0] for i, r in enumerate(edit_resps) if i not in edit_winners and r[0] != 412]
    if bad_edits:
        return ScenarioResult(scenario_id, "publish_vs_edit", "resource", target, "fail", statuses, f"unexpected losing edit statuses: {bad_edits}")
    if final_body.get("bibo:status") != "bibo:draft":
        return ScenarioResult(scenario_id, "publish_vs_edit", "resource", target, "fail", statuses, f"edit won but stored status is {final_body.get('bibo:status')}")
    return ScenarioResult(scenario_id, "publish_vs_edit", "resource", target, "pass", statuses, f"editor-{edit_winners[0]} won; publish refused (412); still draft")


def plan_scenarios(concurrency: int) -> list[dict[str, Any]]:
    precondition_targets = [
        ("precond:folder", "resource", "PUT /folders/{id}"),
        ("precond:field", "resource", "PUT /template-fields/{id}"),
        ("precond:element", "resource", "PUT /template-elements/{id}"),
        ("precond:template", "resource", "PUT /templates/{id}"),
        ("precond:instance", "resource", "PUT /template-instances/{id}"),
        ("precond:value-constraint", "resource", "PUT /value-constraints/{id}"),
        ("precond:template-permissions", "resource", "PUT /templates/{id}/permissions"),
        ("precond:template-publication", "resource", "PATCH /templates/{id}/publication"),
        ("precond:group", "group", "PUT /groups/{id}"),
        ("precond:group-users", "group", "PUT /groups/{id}/users"),
    ]
    put_race_targets = [
        ("race:folder-put", "resource", "PUT /folders/{id}"),
        ("race:field-put", "resource", "PUT /template-fields/{id}"),
        ("race:element-put", "resource", "PUT /template-elements/{id}"),
        ("race:template-put", "resource", "PUT /templates/{id}"),
        ("race:instance-put", "resource", "PUT /template-instances/{id}"),
        ("race:value-constraint-put", "resource", "PUT /value-constraints/{id}"),
        ("race:template-permissions-put", "resource", "PUT /templates/{id}/permissions"),
        ("race:group-put", "group", "PUT /groups/{id}"),
        ("race:group-users-put", "group", "PUT /groups/{id}/users"),
    ]
    rows: list[dict[str, Any]] = []
    for sid, svc, tgt in precondition_targets:
        rows.append({"id": sid, "category": "precondition", "service": svc, "target": tgt, "expected": [428, 412]})
    for sid, svc, tgt in put_race_targets:
        rows.append({"id": sid, "category": "put_race", "service": svc, "target": tgt, "concurrency": concurrency})
    for r in range(1, 4):
        rows.append({"id": f"race:publish-vs-edit-{r}", "category": "publish_vs_edit", "service": "resource", "target": "PATCH /templates/{id}/publication vs PUT /templates/{id}", "concurrency": concurrency})
    rows.append({"id": "race:double-publish", "category": "double_publish", "service": "resource", "target": "PATCH /templates/{id}/publication", "concurrency": min(4, concurrency)})
    rows.append({"id": "race:delete-vs-put", "category": "delete_vs_put", "service": "resource", "target": "DELETE /templates/{id} vs PUT /templates/{id}", "concurrency": min(4, concurrency)})
    return rows


def run_live(args: argparse.Namespace, bases: dict[str, str]) -> list[ScenarioResult]:
    client = HttpClient(insecure_tls=args.insecure_tls)
    tok1, sub1 = keycloak_token(client, args.keycloak_base, args.keycloak_realm, args.user1_login, args.user1_password)
    tok2, sub2 = keycloak_token(client, args.keycloak_base, args.keycloak_realm, args.user2_login, args.user2_password)
    prof1 = fetch_user_profile(client, bases["user"], tok1, sub1)
    prof2 = fetch_user_profile(client, bases["user"], tok2, sub2)
    user1_id = prof1["@id"]
    user2_id = prof2["@id"]
    home_folder_id = prof1["homeFolderId"]
    h1 = {"Authorization": f"Bearer {tok1}"}

    run_id = uuid.uuid4().hex[:8]
    n = args.concurrency
    res_base = bases["resource"]
    grp_base = bases["group"]

    cleanup_urls: list[tuple[str, str]] = []  # (service, url)
    results: list[ScenarioResult] = []

    def must_create(method: str, url: str, body: Any, content_type: str = "application/json") -> tuple[dict[str, Any], str]:
        st, hdrs, txt = client.request(method, url, headers=h1, body=body, content_type=content_type)
        if st not in (200, 201):
            raise RuntimeError(f"Setup {method} {url} failed: HTTP {st} {txt[:300]}")
        parsed = json.loads(txt)
        return parsed, hdrs.get("etag", "")

    def get_json_and_etag(url: str) -> tuple[int, dict[str, Any], str]:
        st, hdrs, txt = client.request("GET", url, headers=h1)
        data = json.loads(txt) if st == 200 and txt else {}
        return st, data, hdrs.get("etag", "")

    def create_draft_template(tag: str) -> tuple[str, dict[str, Any], str]:
        body, etag = must_create(
            "POST",
            f"{res_base}/templates?folder_id={quote_id(folder_id)}",
            _template_yaml(f"ETag Template {tag} {run_id}"),
            content_type=YAML,
        )
        tid = body["@id"]
        cleanup_urls.append(("resource", f"{res_base}/templates/{quote_id(tid)}"))
        return tid, body, etag

    try:
        # 1. Mint disposable container folder, artifacts, and group.
        folder, folder_etag = must_create(
            "POST",
            f"{res_base}/folders",
            {"folderId": home_folder_id, "schema:name": f"ETag Race {run_id}", "schema:description": "Disposable"},
        )
        folder_id = folder["@id"]
        cleanup_urls.append(("resource", f"{res_base}/folders/{quote_id(folder_id)}"))

        field_doc, field_etag = must_create(
            "POST", f"{res_base}/template-fields?folder_id={quote_id(folder_id)}", _field_yaml(f"ETag Field {run_id}"), content_type=YAML
        )
        field_id = field_doc["@id"]
        cleanup_urls.append(("resource", f"{res_base}/template-fields/{quote_id(field_id)}"))

        elem_doc, elem_etag = must_create(
            "POST", f"{res_base}/template-elements?folder_id={quote_id(folder_id)}", _element_yaml(f"ETag Elem {run_id}"), content_type=YAML
        )
        elem_id = elem_doc["@id"]
        cleanup_urls.append(("resource", f"{res_base}/template-elements/{quote_id(elem_id)}"))

        tmpl_id, tmpl_doc, tmpl_etag = create_draft_template("main")

        title_iri = _title_property_iri(tmpl_doc)
        inst_doc, inst_etag = must_create(
            "POST",
            f"{res_base}/template-instances?folder_id={quote_id(folder_id)}",
            _instance_body(tmpl_id, title_iri, f"ETag Inst {run_id}", "initial"),
        )
        inst_id = inst_doc["@id"]
        cleanup_urls.append(("resource", f"{res_base}/template-instances/{quote_id(inst_id)}"))

        vc_doc, vc_etag = must_create(
            "POST", f"{res_base}/value-constraints?folder_id={quote_id(folder_id)}", _vc_yaml(f"ETag VC {run_id}"), content_type=YAML
        )
        vc_id = vc_doc["@id"]
        cleanup_urls.append(("resource", f"{res_base}/value-constraints/{quote_id(vc_id)}"))

        grp_doc, grp_etag = must_create(
            "POST",
            f"{grp_base}/groups",
            {"schema:name": f"ETag Group {run_id}", "schema:description": "Disposable"},
        )
        grp_id = grp_doc["@id"]
        cleanup_urls.append(("group", f"{grp_base}/groups/{quote_id(grp_id)}"))

        _, _perm_doc, perm_etag = get_json_and_etag(f"{res_base}/templates/{quote_id(tmpl_id)}/permissions")
        _, _gusers_doc, gusers_etag = get_json_and_etag(f"{grp_base}/groups/{quote_id(grp_id)}/users")

        # 2. Precondition enforcement (missing If-Match -> 428, stale If-Match -> 412).
        def check_precond(sid: str, svc: str, method: str, url: str, body: Any, ct: str = "application/json") -> None:
            r_miss = client.request(method, url, headers=h1, body=body, content_type=ct)
            r_stale = client.request(method, url, headers={**h1, "If-Match": STALE_ETAG}, body=body, content_type=ct)
            results.append(evaluate_precondition_pair(sid, svc, f"{method} {urllib.parse.urlparse(url).path}", r_miss, r_stale))

        check_precond("precond:folder", "resource", "PUT", f"{res_base}/folders/{quote_id(folder_id)}",
                      {"schema:name": f"ETag Race {run_id}", "schema:description": "precond"})
        check_precond("precond:field", "resource", "PUT", f"{res_base}/template-fields/{quote_id(field_id)}",
                      {**field_doc, "schema:name": f"ETag Field precond {run_id}"})
        check_precond("precond:element", "resource", "PUT", f"{res_base}/template-elements/{quote_id(elem_id)}",
                      {**elem_doc, "schema:name": f"ETag Elem precond {run_id}"})
        check_precond("precond:template", "resource", "PUT", f"{res_base}/templates/{quote_id(tmpl_id)}",
                      {**tmpl_doc, "schema:name": f"ETag Template precond {run_id}"})
        check_precond("precond:instance", "resource", "PUT", f"{res_base}/template-instances/{quote_id(inst_id)}",
                      {**inst_doc, "schema:name": f"ETag Inst precond {run_id}"})
        check_precond("precond:value-constraint", "resource", "PUT", f"{res_base}/value-constraints/{quote_id(vc_id)}",
                      {**vc_doc, "schema:name": f"ETag VC precond {run_id}"})
        check_precond("precond:template-permissions", "resource", "PUT", f"{res_base}/templates/{quote_id(tmpl_id)}/permissions",
                      {"userPermissions": [{"user": {"@id": user2_id}, "role": "viewer"}], "groupPermissions": []})
        check_precond("precond:template-publication", "resource", "PATCH", f"{res_base}/templates/{quote_id(tmpl_id)}/publication",
                      {"newVersion": "0.0.1"})
        check_precond("precond:group", "group", "PUT", f"{grp_base}/groups/{quote_id(grp_id)}",
                      {"schema:name": f"ETag Group precond {run_id}", "schema:description": "precond"})
        check_precond("precond:group-users", "group", "PUT", f"{grp_base}/groups/{quote_id(grp_id)}/users",
                      {"users": [{"user": {"@id": user1_id}, "administrator": True, "member": True}]})

        # 3. Barrier-synchronized N-way PUT races.
        def run_named_put_race(
            sid: str,
            svc: str,
            url: str,
            initial_etag: str,
            make_body: Callable[[int], dict[str, Any]],
            expected_name: Callable[[int], str],
            name_field: str = "schema:name",
        ) -> None:
            tasks = [
                (lambda idx=i: client.request("PUT", url, headers={**h1, "If-Match": initial_etag}, body=make_body(idx)))
                for i in range(n)
            ]
            resps = run_barrier_race(tasks)

            def verify(winner_idx: int, win_etag: str) -> tuple[bool, str]:
                st, stored, final_etag = get_json_and_etag(url)
                if st != 200:
                    return False, f"post-race GET returned HTTP {st}"
                if win_etag and final_etag and etag_revision(final_etag) != etag_revision(win_etag):
                    return False, f"stored ETag {final_etag} (rev {etag_revision(final_etag)}) != winner ETag {win_etag} (rev {etag_revision(win_etag)})"
                got_name = stored.get(name_field)
                want_name = expected_name(winner_idx)
                if got_name != want_name:
                    return False, f"stored {name_field}={got_name!r} != winner worker-{winner_idx} {want_name!r}"
                return True, f"winner=worker-{winner_idx} etag={win_etag} (stored={final_etag})"

            results.append(evaluate_put_race(sid, svc, f"PUT {urllib.parse.urlparse(url).path}", initial_etag, resps, verify))

        run_named_put_race(
            "race:folder-put", "resource", f"{res_base}/folders/{quote_id(folder_id)}", folder_etag,
            lambda i: {"schema:name": f"ETag Folder w{i} {run_id}", "schema:description": f"worker-{i}"},
            lambda i: f"ETag Folder w{i} {run_id}",
        )
        run_named_put_race(
            "race:field-put", "resource", f"{res_base}/template-fields/{quote_id(field_id)}", field_etag,
            lambda i: {**field_doc, "schema:name": f"ETag Field w{i} {run_id}"},
            lambda i: f"ETag Field w{i} {run_id}",
        )
        run_named_put_race(
            "race:element-put", "resource", f"{res_base}/template-elements/{quote_id(elem_id)}", elem_etag,
            lambda i: {**elem_doc, "schema:name": f"ETag Elem w{i} {run_id}"},
            lambda i: f"ETag Elem w{i} {run_id}",
        )
        run_named_put_race(
            "race:template-put", "resource", f"{res_base}/templates/{quote_id(tmpl_id)}", tmpl_etag,
            lambda i: {**tmpl_doc, "schema:name": f"ETag Template w{i} {run_id}"},
            lambda i: f"ETag Template w{i} {run_id}",
        )
        run_named_put_race(
            "race:instance-put", "resource", f"{res_base}/template-instances/{quote_id(inst_id)}", inst_etag,
            lambda i: {**inst_doc, "schema:name": f"ETag Inst w{i} {run_id}", "title": {"@value": f"val-{i}"}},
            lambda i: f"ETag Inst w{i} {run_id}",
        )
        run_named_put_race(
            "race:value-constraint-put", "resource", f"{res_base}/value-constraints/{quote_id(vc_id)}", vc_etag,
            lambda i: {**vc_doc, "schema:name": f"ETag VC w{i} {run_id}"},
            lambda i: f"ETag VC w{i} {run_id}",
        )

        # Template permissions race: alternating viewer vs editor grant for User 2.
        perm_url = f"{res_base}/templates/{quote_id(tmpl_id)}/permissions"
        perm_roles = ["viewer" if i % 2 == 0 else "editor" for i in range(n)]
        perm_resps = run_barrier_race([
            (lambda idx=i: client.request(
                "PUT", perm_url, headers={**h1, "If-Match": perm_etag},
                body={"userPermissions": [{"user": {"@id": user2_id}, "role": perm_roles[idx]}], "groupPermissions": []},
            ))
            for i in range(n)
        ])

        def verify_perm(winner_idx: int, win_etag: str) -> tuple[bool, str]:
            st, stored, final_etag = get_json_and_etag(perm_url)
            if st != 200:
                return False, f"post-race GET permissions returned HTTP {st}"
            if win_etag and final_etag and etag_revision(final_etag) != etag_revision(win_etag):
                return False, f"stored ETag {final_etag} != winner ETag {win_etag}"
            u2 = [g for g in stored.get("userPermissions", []) if g.get("user", {}).get("@id") == user2_id]
            if len(u2) != 1 or u2[0].get("role") != perm_roles[winner_idx]:
                return False, f"stored permissions for user2={u2!r}, expected role={perm_roles[winner_idx]!r}"
            return True, f"winner=worker-{winner_idx} role={perm_roles[winner_idx]} etag={final_etag}"

        results.append(evaluate_put_race("race:template-permissions-put", "resource", "PUT /templates/{id}/permissions", perm_etag, perm_resps, verify_perm))

        run_named_put_race(
            "race:group-put", "group", f"{grp_base}/groups/{quote_id(grp_id)}", grp_etag,
            lambda i: {"schema:name": f"ETag Group w{i} {run_id}", "schema:description": f"worker-{i}"},
            lambda i: f"ETag Group w{i} {run_id}",
        )

        # Group users race: alternating membership sets (user2 member vs absent).
        gusers_url = f"{grp_base}/groups/{quote_id(grp_id)}/users"
        gusers_include_u2 = [i % 2 == 0 for i in range(n)]

        def gusers_payload(idx: int) -> dict[str, Any]:
            users = [{"user": {"@id": user1_id}, "administrator": True, "member": True}]
            if gusers_include_u2[idx]:
                users.append({"user": {"@id": user2_id}, "administrator": False, "member": True})
            return {"users": users}

        gusers_resps = run_barrier_race([
            (lambda idx=i: client.request("PUT", gusers_url, headers={**h1, "If-Match": gusers_etag}, body=gusers_payload(idx)))
            for i in range(n)
        ])

        def verify_gusers(winner_idx: int, win_etag: str) -> tuple[bool, str]:
            st, stored, final_etag = get_json_and_etag(gusers_url)
            if st != 200:
                return False, f"post-race GET group users returned HTTP {st}"
            if win_etag and final_etag and etag_revision(final_etag) != etag_revision(win_etag):
                return False, f"stored ETag {final_etag} != winner ETag {win_etag}"
            member_ids = {u.get("user", {}).get("@id") for u in stored.get("users", [])}
            has_u2 = user2_id in member_ids
            if has_u2 != gusers_include_u2[winner_idx]:
                return False, f"stored user2 membership={has_u2}, expected {gusers_include_u2[winner_idx]}"
            return True, f"winner=worker-{winner_idx} user2_member={has_u2} etag={final_etag}"

        results.append(evaluate_put_race("race:group-users-put", "group", "PUT /groups/{id}/users", gusers_etag, gusers_resps, verify_gusers))

        # 4. Concurrent PATCH /publication vs PUT edits (3 rounds: 0ms, 20ms, 60ms edit stagger so both orderings overlap).
        for rnd, edit_count, edit_delay in ((1, max(1, n - 1), 0.0), (2, 2, 0.02), (3, 2, 0.06)):
            tid, tdoc, tetag = create_draft_template(f"pub-edit-{rnd}")
            draft_name = tdoc["schema:name"]
            t_url = f"{res_base}/templates/{quote_id(tid)}"
            pub_url = f"{t_url}/publication"
            tasks: list[Callable[[], tuple[int, dict[str, str], str]]] = [
                lambda: client.request("PATCH", pub_url, headers={**h1, "If-Match": tetag}, body={"newVersion": "0.0.1"}),
            ]
            delays = [0.0]
            for i in range(edit_count):
                tasks.append(
                    lambda idx=i: client.request(
                        "PUT", t_url, headers={**h1, "If-Match": tetag},
                        body={**tdoc, "schema:name": f"Mutated After Publish r{rnd} w{idx} {run_id}"},
                    )
                )
                delays.append(edit_delay)
            resps = run_barrier_race(tasks, delays=delays)
            pub_resp, edit_resps = resps[0], resps[1:]
            _st, final_doc, final_etag = get_json_and_etag(t_url)
            post_put_status: Optional[int] = None
            if pub_resp[0] == 200:
                post_put_status, _, _ = client.request(
                    "PUT", t_url, headers={**h1, "If-Match": final_etag},
                    body={**final_doc, "schema:name": f"Post-Publish Edit {run_id}"},
                )
            results.append(
                evaluate_publish_vs_edit(
                    f"race:publish-vs-edit-{rnd}",
                    "PATCH /templates/{id}/publication vs PUT /templates/{id}",
                    draft_name,
                    pub_resp,
                    edit_resps,
                    final_doc,
                    post_put_status,
                )
            )

        # 5. Concurrent double-publish race.
        dp_id, _dp_doc, dp_etag = create_draft_template("double-pub")
        dp_url = f"{res_base}/templates/{quote_id(dp_id)}/publication"
        dp_n = min(4, n)
        dp_resps = run_barrier_race([
            (lambda: client.request("PATCH", dp_url, headers={**h1, "If-Match": dp_etag}, body={"newVersion": "0.0.1"}))
            for _ in range(dp_n)
        ])
        dp_statuses = [r[0] for r in dp_resps]
        dp_wins = [s for s in dp_statuses if s == 200]
        dp_bad = [s for s in dp_statuses if s not in (200, 400, 412)]
        if any(s >= 500 for s in dp_statuses):
            results.append(ScenarioResult("race:double-publish", "double_publish", "resource", "PATCH /templates/{id}/publication", "server_error", dp_statuses, "5xx during double-publish race"))
        elif len(dp_wins) != 1 or dp_bad:
            results.append(ScenarioResult("race:double-publish", "double_publish", "resource", "PATCH /templates/{id}/publication", "fail", dp_statuses, f"expected exactly 1x200 and rest 412/400; got {dp_statuses}"))
        else:
            results.append(ScenarioResult("race:double-publish", "double_publish", "resource", "PATCH /templates/{id}/publication", "pass", dp_statuses, "exactly 1 publish succeeded; others refused"))

        # 6. Concurrent DELETE vs PUT race.
        del_id, del_doc, del_etag = create_draft_template("del-put")
        del_url = f"{res_base}/templates/{quote_id(del_id)}"
        del_tasks: list[Callable[[], tuple[int, dict[str, str], str]]] = [
            lambda: client.request("DELETE", del_url, headers={**h1, "If-Match": del_etag}),
        ]
        for i in range(min(3, n - 1)):
            del_tasks.append(
                lambda idx=i: client.request(
                    "PUT", del_url, headers={**h1, "If-Match": del_etag},
                    body={**del_doc, "schema:name": f"Delete Race w{idx} {run_id}"},
                )
            )
        del_resps = run_barrier_race(del_tasks)
        del_statuses = [r[0] for r in del_resps]
        after_st, _, _ = get_json_and_etag(del_url)
        del_won = del_statuses[0] in (200, 204)
        edit_wins = [s for s in del_statuses[1:] if s == 200]
        if any(s >= 500 for s in del_statuses) or after_st >= 500:
            results.append(ScenarioResult("race:delete-vs-put", "delete_vs_put", "resource", "DELETE vs PUT /templates/{id}", "server_error", del_statuses, f"5xx during delete-vs-put (post-GET={after_st})"))
        elif del_won and (edit_wins or after_st != 404):
            results.append(ScenarioResult("race:delete-vs-put", "delete_vs_put", "resource", "DELETE vs PUT /templates/{id}", "fail", del_statuses, f"DELETE won but edit_wins={edit_wins} post-GET={after_st}"))
        elif not del_won and (len(edit_wins) != 1 or after_st != 200):
            results.append(ScenarioResult("race:delete-vs-put", "delete_vs_put", "resource", "DELETE vs PUT /templates/{id}", "fail", del_statuses, f"DELETE lost ({del_statuses[0]}) but edit_wins={edit_wins} post-GET={after_st}"))
        else:
            results.append(ScenarioResult("race:delete-vs-put", "delete_vs_put", "resource", "DELETE vs PUT /templates/{id}", "pass", del_statuses, f"consistent final state (delete_won={del_won}, post_GET={after_st})"))

    finally:
        # Delete children before folder in reverse mint order.
        for _svc, url in reversed(cleanup_urls):
            try:
                st, hdrs, _ = client.request("GET", url, headers=h1)
                if st == 200:
                    del_h = dict(h1)
                    if hdrs.get("etag"):
                        del_h["If-Match"] = hdrs["etag"]
                    client.request("DELETE", url, headers=del_h)
            except Exception:
                pass

    return results


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Concurrent ETag / optimistic-locking and publish-race stress harness.")
    parser.add_argument("--host", default=os.environ.get("CEDAR_HOST", DEFAULT_HOST))
    parser.add_argument("--keycloak-base", default=os.environ.get("CEDAR_KEYCLOAK_BASE", "http://127.0.0.1:8080"))
    parser.add_argument("--keycloak-realm", default=os.environ.get("CEDAR_KEYCLOAK_REALM", "CEDAR"))
    parser.add_argument("--user1-login", default=os.environ.get("CEDAR_FRONTEND_local_USER1_LOGIN", "test1@test.com"))
    parser.add_argument("--user1-password", default=os.environ.get("CEDAR_FRONTEND_local_USER1_PASSWORD", "test1"))
    parser.add_argument("--user2-login", default=os.environ.get("CEDAR_FRONTEND_local_USER2_LOGIN", "test2@test.com"))
    parser.add_argument("--user2-password", default=os.environ.get("CEDAR_FRONTEND_local_USER2_PASSWORD", "test2"))
    parser.add_argument("--http-local", action="store_true", help="Address services on http://127.0.0.1:<port>.")
    parser.add_argument("--insecure-tls", action="store_true", help="Disable TLS verification for local .orgx certs.")
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY, help="Concurrent writers per race (default 8).")
    parser.add_argument("--output", type=Path, help="Directory to write report.json.")
    parser.add_argument("--plan", action="store_true", help="Print scenario plan JSON without contacting any service.")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    if args.concurrency < 2:
        print("--concurrency must be >= 2", file=sys.stderr)
        return 2
    bases = resolve_bases(args.host, dict(os.environ), http_local=args.http_local)
    if args.plan:
        scenarios = plan_scenarios(args.concurrency)
        print(json.dumps({"bases": bases, "concurrency": args.concurrency, "scenarioCount": len(scenarios), "scenarios": scenarios}, indent=2))
        return 0

    results = run_live(args, bases)
    passed = sum(1 for r in results if r.outcome == "pass")
    failed = sum(1 for r in results if r.outcome != "pass")
    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "bases": bases,
        "concurrency": args.concurrency,
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "results": [asdict(r) for r in results],
    }
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    for r in results:
        tag = "PASS" if r.outcome == "pass" else r.outcome.upper()
        print(f"[{tag}] {r.id} ({r.target}): statuses={r.statuses} — {r.detail}")
    print(f"\nETag race summary: {passed}/{len(results)} passed, {failed} failed (concurrency={args.concurrency}).")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
