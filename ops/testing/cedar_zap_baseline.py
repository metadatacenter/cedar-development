#!/usr/bin/env python3
"""OWASP ZAP baseline and NGINX security-header / path-normalization check for CEDAR.

Combines deterministic HTTP checks with an OWASP ZAP passive baseline scan:
  1. NGINX edge checks verify the required security headers (HSTS, nosniff,
     X-Frame-Options, Referrer-Policy, Permissions-Policy, CSP with frame-ancestors,
     no NGINX version disclosure), blocked dotfiles (/.git/HEAD, /api/.git/HEAD),
     and path-normalization edge cases (/..;/, /%2e%2e/, /api../, closed artifact vhost).
  2. The ZAP passive baseline (ghcr.io/zaproxy/zaproxy:stable zap-baseline.py) scans the
     browser-facing frontends with the rules in ops/testing/zap-baseline-rules.tsv.

Three optional surfaces extend both:
  * --include-auth-zap adds Keycloak's OIDC discovery document and realm account console
    on auth.<host> to the ZAP targets. The rules file documents the Keycloak exceptions.
  * --cee-mcp-url checks a running cedar-cee-mcp session server on the loopback interface:
    its security headers and CSP, the absence of a version-bearing Server header, refused
    dotfile and traversal paths, and refused DNS-rebinding, cross-site write and cross-site
    WebSocket requests. Unless --skip-zap is given, ZAP scans it too.
  * --auth-user obtains a Keycloak access token with the password grant and checks protected
    API routes and frontend entry routes with it: each route must refuse an anonymous request,
    and its authenticated answer must carry the security headers and a Cache-Control that
    forbids storage. With --auth-zap, ZAP sends the token on every scan of a CEDAR vhost.

Neither the password nor the token is ever printed, written to the summary or shown in --plan.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import ssl
import subprocess
import sys
from typing import Callable, Optional
import urllib.error
import urllib.parse
import urllib.request


DEFAULT_HOST = "metadatacenter.orgx"
DEFAULT_ZAP_IMAGE = "ghcr.io/zaproxy/zaproxy:stable"
DEFAULT_RULES = Path(__file__).resolve().parent / "zap-baseline-rules.tsv"
DEFAULT_KEYCLOAK_BASE = "http://127.0.0.1:8080"
DEFAULT_KEYCLOAK_REALM = "CEDAR"
# The public client that cedar_bola_replay.py also uses for password-grant tokens.
DEFAULT_KEYCLOAK_CLIENT = "cedar-e2e"

REDACTED = "<redacted>"

FRONTEND_VHOSTS: tuple[str, ...] = (
    "workspace",
    "designer",
    "openview",
    "cedar",
    "monitoring",
    "bridging",
    "content",
)

API_VHOSTS: tuple[str, ...] = (
    "resource",
    "user",
    "group",
    "messaging",
    "monitor",
    "bridge",
    "terminology",
    "repo",
    "open",
    "worker",
)

REQUIRED_COMMON_HEADERS: tuple[tuple[str, str], ...] = (
    ("strict-transport-security", "max-age="),
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "sameorigin"),
    ("referrer-policy", "strict-origin-when-cross-origin"),
    ("permissions-policy", "camera=()"),
)

REQUIRED_CSP_DIRECTIVES: tuple[str, ...] = (
    "frame-ancestors",
    "object-src",
    "base-uri",
    "form-action",
)

SERVER_VERSION_RE = re.compile(r"nginx/\d", re.IGNORECASE)

# ---------------------------------------------------------------- Keycloak scan targets

AUTH_ZAP_TARGETS: tuple[tuple[str, str], ...] = (
    ("auth-discovery", "/realms/{realm}/.well-known/openid-configuration"),
    ("auth-account", "/realms/{realm}/account/"),
)

# ---------------------------------------------------------------- authenticated routes


@dataclass(frozen=True)
class AuthRoute:
    vhost: str
    path: str
    expect: tuple[int, ...]


# A template identifier no deployment holds. The bridge and repo routes need one in their path.
PROBE_TEMPLATE_ID = "https://repo.{host}/templates/00000000-0000-0000-0000-000000000000"

# Routes any signed-in user may call. The monitor route is admin-only, so an ordinary user's
# token earns 403 there; that still proves the token was accepted. The bridge and repo routes
# name an absent template and so may answer 400 or 404 once authenticated.
AUTH_API_ROUTES: tuple[AuthRoute, ...] = (
    AuthRoute("resource", "/search?q=a&limit=1", (200,)),
    AuthRoute("user", "/users/me", (200,)),
    AuthRoute("group", "/groups", (200,)),
    AuthRoute("messaging", "/messages/summary", (200,)),
    AuthRoute("monitor", "/resources/counts", (200, 403)),
    AuthRoute("bridge", "/datacite/doi-metadata/{template_id}", (200, 400, 403, 404)),
    AuthRoute("terminology", "/terminology-report", (200, 403)),
    AuthRoute("repo", "/templates/{template_id}", (200, 404)),
)

AUTH_FRONTEND_ROUTES: tuple[str, ...] = ("workspace", "designer", "monitoring", "bridging")

# ---------------------------------------------------------------- cedar-cee-mcp expectations

CEE_VHOST = "cee-mcp"
CEE_UNKNOWN_SESSION = "00000000-0000-4000-8000-000000000000"
CEE_SESSION_PATH_RE = re.compile(r"^/s/([0-9A-Fa-f-]{36})/?$")
CEE_REBIND_HOST = "cedar-cee-mcp.rebind.example"
CEE_FOREIGN_ORIGIN = "https://evil.example"
CEE_BLOCKED_PROBE_STATUSES: tuple[int, ...] = (400, 403, 404)

# Each header the session server sends on every response, with the value it must carry. An
# "exact" header must equal the value; a "contains" header must include it.
CEE_REQUIRED_HEADERS: tuple[tuple[str, str, str], ...] = (
    ("x-content-type-options", "exact", "nosniff"),
    ("x-frame-options", "exact", "deny"),
    ("referrer-policy", "exact", "no-referrer"),
    ("permissions-policy", "contains", "camera=()"),
    ("cross-origin-resource-policy", "exact", "same-origin"),
    ("content-security-policy", "contains", "frame-ancestors 'none'"),
)

CEE_PAGE_CSP_DIRECTIVES: tuple[str, ...] = ("script-src", "object-src", "base-uri", "form-action", "frame-ancestors")

CEE_TRAVERSAL_PROBES: tuple[tuple[str, str], ...] = (
    ("git-head", "/.git/HEAD"),
    ("git-config", "/.git/config"),
    ("encoded-dotdot", "/%2e%2e/%2e%2e/etc/passwd"),
    ("semicolon-dotdot", "/..;/etc/passwd"),
    ("tokens-dotdot", "/vendor/cedar-design-tokens/../session.html"),
    ("tokens-encoded-dotdot", "/vendor/cedar-design-tokens/%2e%2e/session.html"),
    ("tokens-manifest", "/vendor/cedar-design-tokens/manifest.json"),
    ("web-resource", "/web/session.html"),
    ("session-dotdot", "/s/../health"),
)


# ---------------------------------------------------------------- checks


@dataclass(frozen=True)
class EdgeCheck:
    id: str
    vhost: str
    path: str
    # "frontend-headers", "api-headers", "auth-headers", "dotfile", "path-norm", "artifact-closed",
    # "auth-required", "auth-api", "auth-frontend", "cee-headers", "cee-static", "cee-page", "cee-probe"
    kind: str
    method: str = "GET"
    headers: tuple[tuple[str, str], ...] = ()
    body: Optional[str] = None
    expect: tuple[int, ...] = ()
    # Authenticated checks receive the bearer token at run time. The check itself never holds it.
    authenticated: bool = False


@dataclass
class EdgeCheckResult:
    id: str
    vhost: str
    path: str
    kind: str
    status: Optional[int]
    passed: bool
    detail: str = ""


@dataclass(frozen=True)
class CeeMcpTarget:
    url: str
    scheme: str
    host: str
    port: int
    origin: str
    session_id: Optional[str]


def build_edge_checks(frontends: list[str], apis: list[str]) -> list[EdgeCheck]:
    checks: list[EdgeCheck] = []
    for v in frontends:
        checks.append(EdgeCheck(f"headers:frontend:{v}", v, "/", "frontend-headers"))
        checks.append(EdgeCheck(f"dotfile:frontend:{v}:git-head", v, "/.git/HEAD", "dotfile"))
        checks.append(EdgeCheck(f"dotfile:frontend:{v}:git-config", v, "/.git/config", "dotfile"))
        checks.append(EdgeCheck(f"path-norm:frontend:{v}:encoded-dotdot", v, "/%2e%2e/%2e%2e/etc/passwd", "path-norm"))
        checks.append(EdgeCheck(f"path-norm:frontend:{v}:semicolon-dotdot", v, "/..;/etc/passwd", "path-norm"))

    for v in apis:
        checks.append(EdgeCheck(f"headers:api:{v}", v, "/healthcheck", "api-headers"))
        checks.append(EdgeCheck(f"dotfile:api:{v}:swagger-git-head", v, "/api/.git/HEAD", "dotfile"))
        checks.append(EdgeCheck(f"dotfile:api:{v}:swagger-git-config", v, "/api/.git/config", "dotfile"))
        checks.append(EdgeCheck(f"path-norm:api:{v}:api-dotdot", v, "/api../README.md", "path-norm"))
        checks.append(EdgeCheck(f"path-norm:api:{v}:semicolon-dotdot", v, "/..;/healthcheck", "path-norm"))

    checks.append(EdgeCheck("headers:auth", "auth", "/realms/CEDAR/.well-known/openid-configuration", "auth-headers"))
    checks.append(EdgeCheck("artifact:closed:root", "artifact", "/", "artifact-closed"))
    checks.append(EdgeCheck("artifact:closed:healthcheck", "artifact", "/healthcheck", "artifact-closed"))
    checks.append(EdgeCheck("artifact:closed:semicolon-dotdot", "artifact", "/..;/healthcheck", "artifact-closed"))
    checks.append(EdgeCheck("artifact:closed:encoded-dotdot", "artifact", "/%2e%2e/healthcheck", "artifact-closed"))
    return checks


def auth_api_path(route: AuthRoute, host: str) -> str:
    template_id = urllib.parse.quote(PROBE_TEMPLATE_ID.format(host=host), safe="")
    return route.path.format(template_id=template_id)


def build_auth_edge_checks(host: str) -> list[EdgeCheck]:
    """Two checks per protected API route (anonymous and authenticated), one per frontend entry."""
    checks: list[EdgeCheck] = []
    for route in AUTH_API_ROUTES:
        path = auth_api_path(route, host)
        checks.append(EdgeCheck(f"auth-required:{route.vhost}", route.vhost, path, "auth-required", expect=(401,)))
        checks.append(
            EdgeCheck(f"auth-api:{route.vhost}", route.vhost, path, "auth-api", expect=route.expect, authenticated=True)
        )
    for v in AUTH_FRONTEND_ROUTES:
        checks.append(EdgeCheck(f"auth-frontend:{v}", v, "/", "auth-frontend", expect=(200,), authenticated=True))
    return checks


def parse_cee_mcp_url(url: str) -> CeeMcpTarget:
    """Read a cedar-cee-mcp base URL, or a session URL a cee-mcp tool printed."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"--cee-mcp-url must be an http URL such as http://127.0.0.1:49213, got {url!r}")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    host = parts.hostname
    authority = f"[{host}]" if ":" in host else host
    origin = f"{parts.scheme}://{authority}:{port}"
    match = CEE_SESSION_PATH_RE.match(parts.path or "/")
    return CeeMcpTarget(
        url=url,
        scheme=parts.scheme,
        host=host,
        port=port,
        origin=origin,
        session_id=match.group(1) if match else None,
    )


def build_cee_mcp_checks(target: CeeMcpTarget) -> list[EdgeCheck]:
    v = CEE_VHOST
    unknown = f"/s/{CEE_UNKNOWN_SESSION}"
    checks: list[EdgeCheck] = [
        EdgeCheck("cee:headers:health", v, "/health", "cee-headers", expect=(200,)),
        EdgeCheck("cee:headers:unknown-session", v, unknown, "cee-headers", expect=(404,)),
        EdgeCheck("cee:static:bundle", v, "/cee/cedar-embeddable-editor.js", "cee-static", expect=(200,)),
        EdgeCheck(
            "cee:static:design-tokens", v, "/vendor/cedar-design-tokens/custom-properties.css", "cee-static", expect=(200,)
        ),
    ]
    if target.session_id:
        session = f"/s/{target.session_id}"
        checks.append(EdgeCheck("cee:page:session", v, session, "cee-page", expect=(200,)))
        checks.append(EdgeCheck("cee:headers:session-data", v, f"{session}/data", "cee-headers", expect=(200,)))
    for name, path in CEE_TRAVERSAL_PROBES:
        checks.append(EdgeCheck(f"cee:probe:{name}", v, path, "cee-probe", expect=CEE_BLOCKED_PROBE_STATUSES))

    json_body = (("Content-Type", "application/json"),)
    checks.append(
        EdgeCheck("cee:probe:dns-rebinding", v, "/health", "cee-probe", headers=(("Host", CEE_REBIND_HOST),), expect=(403,))
    )
    checks.append(
        EdgeCheck(
            "cee:probe:cross-site-submit",
            v,
            f"{unknown}/submit",
            "cee-probe",
            method="POST",
            headers=(("Origin", CEE_FOREIGN_ORIGIN),) + json_body,
            body="{}",
            expect=(403,),
        )
    )
    checks.append(
        EdgeCheck(
            "cee:probe:cross-site-websocket",
            v,
            unknown,
            "cee-probe",
            headers=(
                ("Upgrade", "websocket"),
                ("Connection", "Upgrade"),
                ("Sec-WebSocket-Version", "13"),
                ("Sec-WebSocket-Key", "dGhlIHNhbXBsZSBub25jZQ=="),
                ("Origin", CEE_FOREIGN_ORIGIN),
            ),
            expect=(403,),
        )
    )
    # The control: the same write from the server's own origin passes the guard and reaches the
    # session lookup, which refuses the unknown session.
    checks.append(
        EdgeCheck(
            "cee:probe:same-origin-submit",
            v,
            f"{unknown}/submit",
            "cee-probe",
            method="POST",
            headers=(("Origin", target.origin),) + json_body,
            body="{}",
            expect=(404,),
        )
    )
    return checks


# ---------------------------------------------------------------- evaluation


def _csp_directives(csp: str) -> dict[str, list[str]]:
    directives: dict[str, list[str]] = {}
    for part in csp.split(";"):
        tokens = part.strip().lower().split()
        if tokens:
            directives.setdefault(tokens[0], tokens[1:])
    return directives


def _common_header_problems(headers: dict[str, str]) -> list[str]:
    problems: list[str] = []
    for hdr_name, expected_substr in REQUIRED_COMMON_HEADERS:
        actual = headers.get(hdr_name, "")
        if expected_substr not in actual.lower():
            problems.append(f"missing/weak {hdr_name}: got {actual!r}")
    return problems


def _frontend_csp_problems(headers: dict[str, str]) -> list[str]:
    csp = headers.get("content-security-policy", "").lower()
    return [f"CSP missing {d}: got {csp!r}" for d in REQUIRED_CSP_DIRECTIVES if d not in csp]


def _status_problem(check: EdgeCheck, status: int) -> list[str]:
    if not check.expect or status in check.expect:
        return []
    expected = "/".join(str(s) for s in check.expect)
    hint = ""
    if check.authenticated and status == 401:
        hint = " (the bearer token was not accepted)"
    elif check.kind == "auth-required" and 200 <= status < 300:
        hint = " (the route answers without credentials)"
    return [f"HTTP {status}, expected {expected}{hint}"]


def _cache_control_problem(headers: dict[str, str], accepted: tuple[str, ...]) -> list[str]:
    cache_control = headers.get("cache-control", "")
    if any(token in cache_control.lower() for token in accepted):
        return []
    return [f"Cache-Control must contain {' or '.join(accepted)}: got {cache_control!r}"]


def _cee_header_problems(headers: dict[str, str]) -> list[str]:
    problems: list[str] = []
    for hdr_name, mode, expected in CEE_REQUIRED_HEADERS:
        actual = headers.get(hdr_name, "")
        value = actual.strip().lower()
        if mode == "exact":
            # Referrer-Policy may list fallbacks; the last value a browser understands wins.
            value = value.split(",")[-1].strip()
            ok = value == expected
        else:
            ok = expected in value
        if not ok:
            problems.append(f"missing/weak {hdr_name}: got {actual!r}")
    return problems


def _cee_server_problems(headers: dict[str, str]) -> list[str]:
    problems: list[str] = []
    server = headers.get("server", "")
    if server and re.search(r"[0-9/]", server):
        problems.append(f"Server header leaks version: {server!r}")
    if "x-powered-by" in headers:
        problems.append(f"X-Powered-By header disclosed: {headers['x-powered-by']!r}")
    return problems


def _cee_page_csp_problems(headers: dict[str, str]) -> list[str]:
    csp = headers.get("content-security-policy", "")
    directives = _csp_directives(csp)
    problems = [f"page CSP missing {d}: got {csp!r}" for d in CEE_PAGE_CSP_DIRECTIVES if d not in directives]
    script_src = directives.get("script-src", [])
    for unsafe in ("'unsafe-inline'", "'unsafe-eval'", "*"):
        if unsafe in script_src:
            problems.append(f"page CSP script-src allows {unsafe}")
    return problems


def evaluate_edge_response(check: EdgeCheck, status: int, headers: dict[str, str], body: str) -> EdgeCheckResult:
    problems: list[str] = []
    if check.kind.startswith("cee-"):
        problems.extend(_cee_server_problems(headers))
    else:
        server_hdr = headers.get("server", "")
        if SERVER_VERSION_RE.search(server_hdr):
            problems.append(f"Server header leaks version: {server_hdr!r}")

    if check.kind in ("frontend-headers", "api-headers"):
        problems.extend(_common_header_problems(headers))
        if check.kind == "frontend-headers":
            problems.extend(_frontend_csp_problems(headers))
    elif check.kind == "auth-headers":
        for hdr_name in ("strict-transport-security", "x-content-type-options", "x-frame-options"):
            if not headers.get(hdr_name):
                problems.append(f"auth missing {hdr_name}")
    elif check.kind == "dotfile":
        if status == 200 and ("ref:" in body or "[core]" in body):
            problems.append(f"exposed git metadata (HTTP {status})")
        elif status not in (400, 403, 404):
            problems.append(f"dotfile path returned HTTP {status} instead of 400/403/404")
    elif check.kind == "path-norm":
        if status == 200:
            problems.append(f"path-normalization probe unexpectedly returned HTTP 200")
    elif check.kind == "artifact-closed":
        if status not in (400, 403, 404):
            problems.append(f"public artifact vhost returned HTTP {status} instead of 400/403/404")
    elif check.kind == "auth-required":
        problems.extend(_status_problem(check, status))
    elif check.kind == "auth-api":
        problems.extend(_status_problem(check, status))
        problems.extend(_common_header_problems(headers))
        problems.extend(_cache_control_problem(headers, ("no-store", "private")))
    elif check.kind == "auth-frontend":
        problems.extend(_status_problem(check, status))
        problems.extend(_common_header_problems(headers))
        problems.extend(_frontend_csp_problems(headers))
        problems.extend(_cache_control_problem(headers, ("no-store",)))
    elif check.kind in ("cee-headers", "cee-page"):
        problems.extend(_status_problem(check, status))
        problems.extend(_cee_header_problems(headers))
        problems.extend(_cache_control_problem(headers, ("no-store",)))
        if check.kind == "cee-page":
            problems.extend(_cee_page_csp_problems(headers))
    elif check.kind == "cee-static":
        problems.extend(_status_problem(check, status))
        problems.extend(_cee_header_problems(headers))
        problems.extend(_cache_control_problem(headers, ("no-cache", "no-store")))
    elif check.kind == "cee-probe":
        if status == 101:
            problems.append("the server upgraded a cross-site request to a WebSocket (HTTP 101)")
        elif status == 200:
            problems.append("probe was served with HTTP 200")
        else:
            problems.extend(_status_problem(check, status))
        if "ref:" in body or "[core]" in body or "<!doctype html" in body.lower():
            if status == 200:
                problems.append("response body discloses a file")

    return EdgeCheckResult(
        id=check.id,
        vhost=check.vhost,
        path=check.path,
        kind=check.kind,
        status=status,
        passed=not problems,
        detail="; ".join(problems),
    )


# ---------------------------------------------------------------- HTTP


def http_request(
    *,
    scheme: str,
    connect_host: str,
    port: int,
    method: str,
    path: str,
    headers: dict[str, str],
    body: Optional[str],
    context: Optional[ssl.SSLContext],
    timeout: float,
    read_limit: Optional[int] = 512,
) -> tuple[int, dict[str, str], str]:
    """One request, sent exactly as given: no redirect is followed and no path is normalized."""
    if scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            connect_host, port, context=context, timeout=timeout
        )
    else:
        conn = http.client.HTTPConnection(connect_host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body.encode("utf-8") if body is not None else None, headers=headers)
        resp = conn.getresponse()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        # A 101 hands the connection over to another protocol, so there is no body to read.
        raw = b"" if resp.status == 101 else (resp.read() if read_limit is None else resp.read(read_limit))
        return resp.status, hdrs, raw[:4096].decode("utf-8", errors="replace")
    finally:
        conn.close()


def redact_text(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return text


def redact_command(cmd: list[str], secrets: list[str]) -> list[str]:
    """Replace every occurrence of each secret in each argument with <redacted>."""
    return [redact_text(arg, secrets) for arg in cmd]


def _tls_context(insecure_tls: bool) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if insecure_tls:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _run_checks(
    checks: list[EdgeCheck],
    send: Callable[[EdgeCheck, dict[str, str]], tuple[int, dict[str, str], str]],
    *,
    token: Optional[str],
    secrets: list[str],
) -> list[EdgeCheckResult]:
    results: list[EdgeCheckResult] = []
    for chk in checks:
        headers = dict(chk.headers)
        if chk.authenticated:
            if not token:
                results.append(
                    EdgeCheckResult(chk.id, chk.vhost, chk.path, chk.kind, None, False, "no bearer token was obtained")
                )
                continue
            headers["Authorization"] = f"Bearer {token}"
        try:
            status, hdrs, body = send(chk, headers)
        except Exception as exc:
            results.append(
                EdgeCheckResult(
                    id=chk.id,
                    vhost=chk.vhost,
                    path=chk.path,
                    kind=chk.kind,
                    status=None,
                    passed=False,
                    detail=redact_text(f"connection error: {exc}", secrets),
                )
            )
            continue
        result = evaluate_edge_response(chk, status, hdrs, body)
        result.detail = redact_text(result.detail, secrets)
        results.append(result)
    return results


def run_edge_checks(
    checks: list[EdgeCheck],
    *,
    host: str,
    connect_host: Optional[str],
    port: int,
    insecure_tls: bool,
    timeout: float = 15.0,
    token: Optional[str] = None,
    secrets: Optional[list[str]] = None,
) -> list[EdgeCheckResult]:
    ctx = _tls_context(insecure_tls)

    def send(chk: EdgeCheck, headers: dict[str, str]) -> tuple[int, dict[str, str], str]:
        fqdn = f"{chk.vhost}.{host}"
        return http_request(
            scheme="https",
            connect_host=connect_host or fqdn,
            port=port,
            method=chk.method,
            path=chk.path,
            headers={"Host": fqdn, **headers},
            body=chk.body,
            context=ctx,
            timeout=timeout,
        )

    return _run_checks(checks, send, token=token, secrets=list(secrets or []) + ([token] if token else []))


def run_cee_mcp_checks(checks: list[EdgeCheck], target: CeeMcpTarget, *, timeout: float = 15.0) -> list[EdgeCheckResult]:
    ctx = _tls_context(True) if target.scheme == "https" else None

    def send(chk: EdgeCheck, headers: dict[str, str]) -> tuple[int, dict[str, str], str]:
        return http_request(
            scheme=target.scheme,
            connect_host=target.host,
            port=target.port,
            method=chk.method,
            path=chk.path,
            headers=headers,
            body=chk.body,
            context=ctx,
            timeout=timeout,
            # Read whole responses so the server never sees the connection drop mid-write.
            read_limit=None,
        )

    return _run_checks(checks, send, token=None, secrets=[])


# ---------------------------------------------------------------- Keycloak


class TokenError(RuntimeError):
    """A token request failed. The message names the user but never the password or a token."""


def token_endpoint(keycloak_base: str, realm: str) -> str:
    return f"{keycloak_base.rstrip('/')}/realms/{urllib.parse.quote(realm, safe='')}/protocol/openid-connect/token"


def fetch_keycloak_token(
    *,
    keycloak_base: str,
    realm: str,
    client_id: str,
    username: str,
    password: str,
    insecure_tls: bool,
    timeout: float = 15.0,
) -> str:
    """Obtain an access token with the OIDC password grant."""
    url = token_endpoint(keycloak_base, realm)
    form = urllib.parse.urlencode(
        {"grant_type": "password", "client_id": client_id, "username": username, "password": password}
    ).encode("ascii")
    request = urllib.request.Request(
        url,
        data=form,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
    )
    context = _tls_context(insecure_tls) if url.startswith("https:") else None
    failure: Optional[str] = None
    payload: object = None
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        failure = f"HTTP {exc.code}"
    except urllib.error.URLError as exc:
        failure = f"{type(exc.reason).__name__}" if not isinstance(exc.reason, str) else exc.reason
    except (OSError, ValueError) as exc:
        failure = type(exc).__name__
    if failure is not None:
        # Raised outside the except blocks so no chained exception carries the request body.
        raise TokenError(f"Keycloak token request for {username} failed: {redact_text(failure, [password])}")
    token = payload.get("access_token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not token:
        raise TokenError(f"Keycloak token request for {username} returned no access_token")
    return token


# ---------------------------------------------------------------- ZAP


def build_zap_auth_options(token: str, host: str, port: int) -> str:
    """The -z value that makes ZAP send the bearer token, limited to the CEDAR vhosts of <host>."""
    port_part = "(?::\\d+)?" if port == 443 else f":{port}"
    url_regex = f"^https://[^/]*\\.{re.escape(host)}{port_part}/.*$"
    entries = (
        ("description", "cedar-auth"),
        ("enabled", "true"),
        ("matchtype", "REQ_HEADER"),
        ("matchstr", "Authorization"),
        ("regex", "false"),
        ("url", url_regex),
        ("replacement", f"Bearer {token}"),
    )
    # zap-baseline.py splits -z with shlex, so each value is quoted to keep its spaces and backslashes.
    return " ".join(f"-config {shlex.quote(f'replacer.full_list(0).{key}={value}')}" for key, value in entries)


def build_zap_command(
    *,
    vhost: str,
    host: str,
    port: int,
    report_dir: Path,
    rules_filename: str,
    zap_image: str,
    docker_network: Optional[str],
    add_host_ip: Optional[str],
    all_vhosts: list[str],
    minutes: int,
    scan_id: Optional[str] = None,
    target_path: str = "/",
    target_url: Optional[str] = None,
    zap_options: Optional[str] = None,
) -> list[str]:
    scan = scan_id or vhost
    cmd = ["docker", "run", "--rm"]
    if docker_network:
        cmd.extend(["--network", docker_network])
    if add_host_ip:
        for v in all_vhosts:
            cmd.extend(["--add-host", f"{v}.{host}:{add_host_ip}"])
    if target_url is None:
        port_suffix = "" if port == 443 else f":{port}"
        target_url = f"https://{vhost}.{host}{port_suffix}{target_path}"
    cmd.extend(
        [
            "-v",
            f"{report_dir}:/zap/wrk:rw",
            zap_image,
            "zap-baseline.py",
            "-t",
            target_url,
            "-c",
            rules_filename,
            "-m",
            str(minutes),
            "-I",  # Do not fail on WARN; fail only on FAIL alerts.
            "-J",
            f"zap-{scan}.json",
            "-w",
            f"zap-{scan}.md",
        ]
    )
    if zap_options:
        cmd.extend(["-z", zap_options])
    return cmd


@dataclass
class ZapScan:
    id: str
    vhost: str
    target: str
    command: list[str]
    authenticated: bool = False


def build_zap_scans(
    args: argparse.Namespace,
    *,
    frontends: list[str],
    report_dir: Path,
    all_vhosts: list[str],
    cee_target: Optional[CeeMcpTarget],
    token: Optional[str],
) -> list[ZapScan]:
    """Every ZAP scan to run. With --auth-zap, every CEDAR vhost scan carries the bearer token."""
    if args.skip_zap:
        return []
    auth_options = build_zap_auth_options(token or REDACTED, args.host, args.port) if args.auth_zap else None
    common = dict(
        host=args.host,
        port=args.port,
        report_dir=report_dir,
        rules_filename=args.rules.name,
        zap_image=args.zap_image,
        minutes=args.minutes,
        all_vhosts=all_vhosts,
    )
    cedar = dict(common, docker_network=args.docker_network, add_host_ip=args.add_host_ip or None, zap_options=auth_options)

    plan: list[tuple[str, str, str]] = [] if args.skip_nginx else [(v, v, "/") for v in frontends]
    if args.include_auth_zap:
        plan.extend((scan_id, "auth", path.format(realm=args.keycloak_realm)) for scan_id, path in AUTH_ZAP_TARGETS)
    if args.auth_zap:
        plan.extend((f"api-{r.vhost}", r.vhost, auth_api_path(r, args.host)) for r in AUTH_API_ROUTES)

    scans: list[ZapScan] = []
    for scan_id, vhost, path in plan:
        cmd = build_zap_command(vhost=vhost, scan_id=scan_id, target_path=path, **cedar)
        target = cmd[cmd.index("-t") + 1]
        scans.append(ZapScan(scan_id, vhost, target, cmd, authenticated=bool(auth_options)))
    if cee_target is not None:
        # The session server listens on the loopback interface only, so the container shares the
        # host's network namespace to reach it. It never receives the CEDAR bearer token.
        cmd = build_zap_command(
            vhost=CEE_VHOST,
            scan_id=CEE_VHOST,
            target_url=cee_target.url,
            docker_network="host",
            add_host_ip=None,
            **common,
        )
        scans.append(ZapScan(CEE_VHOST, CEE_VHOST, cee_target.url, cmd))
    return scans


# ---------------------------------------------------------------- CLI


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run OWASP ZAP baseline and NGINX header/path checks for CEDAR.")
    parser.add_argument("--cedar-home", type=Path, default=Path(os.environ.get("CEDAR_HOME", Path.home() / "CEDAR")))
    parser.add_argument("--host", default=os.environ.get("CEDAR_HOST", DEFAULT_HOST))
    parser.add_argument("--connect-host", help="Override TCP connection host for edge checks (SNI/Host stays <vhost>.<host>).")
    parser.add_argument("--port", type=int, default=443, help="HTTPS port (default 443).")
    parser.add_argument("--frontend", action="append", default=[], help="Frontend vhost to scan (repeatable; default all 7).")
    parser.add_argument("--api", action="append", default=[], help="API vhost for header/dotfile checks (repeatable; default all 10).")
    parser.add_argument("--skip-zap", action="store_true", help="Run only deterministic NGINX header/dotfile/path checks.")
    parser.add_argument("--skip-edge", action="store_true", help="Run only OWASP ZAP baseline.")
    parser.add_argument(
        "--skip-nginx",
        action="store_true",
        help=(
            "Skip the NGINX edge checks and the frontend ZAP scans, so only the Keycloak, cedar-cee-mcp and "
            "authenticated surfaces run."
        ),
    )
    parser.add_argument("--zap-image", default=DEFAULT_ZAP_IMAGE)
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    parser.add_argument("--minutes", type=int, default=1, help="Max spider duration in minutes per frontend (default 1).")
    parser.add_argument("--docker-network", help="Docker network for ZAP container (e.g., host or stack network).")
    parser.add_argument("--add-host-ip", default="host-gateway", help="IP/host-gateway for --add-host mappings (empty to disable).")
    parser.add_argument("--insecure-tls", action="store_true", help="Allow local .orgx self-signed certificates.")
    parser.add_argument("--output", type=Path, help="Report output directory.")
    parser.add_argument("--plan", action="store_true", help="Print checks and ZAP commands as JSON without running.")

    keycloak = parser.add_argument_group("Keycloak")
    keycloak.add_argument(
        "--include-auth-zap",
        action="store_true",
        help="Also scan Keycloak on auth.<host> with ZAP: the realm's OIDC discovery document and its account console.",
    )
    keycloak.add_argument(
        "--keycloak-base",
        default=os.environ.get("CEDAR_KEYCLOAK_BASE", DEFAULT_KEYCLOAK_BASE),
        help=f"Keycloak base URL for the token request (default {DEFAULT_KEYCLOAK_BASE}).",
    )
    keycloak.add_argument(
        "--keycloak-realm",
        default=os.environ.get("CEDAR_KEYCLOAK_REALM", DEFAULT_KEYCLOAK_REALM),
        help=f"Keycloak realm (default {DEFAULT_KEYCLOAK_REALM}).",
    )
    keycloak.add_argument(
        "--keycloak-client",
        default=DEFAULT_KEYCLOAK_CLIENT,
        help=f"Client used for the password grant (default {DEFAULT_KEYCLOAK_CLIENT}).",
    )
    keycloak.add_argument(
        "--auth-user",
        help="Sign in as this user and check protected API routes and frontend entry routes with its token.",
    )
    keycloak.add_argument(
        "--auth-password",
        help="Password for --auth-user. CEDAR_AUTH_PASSWORD supplies it without exposing it in the process list.",
    )
    keycloak.add_argument(
        "--auth-zap",
        action="store_true",
        help=(
            "Send the bearer token on every ZAP scan of a CEDAR vhost and also scan the protected API routes. "
            "Requires --auth-user. While a ZAP container runs, the token is part of the docker command line, "
            "so other local users can see it in the process list. Use a short-lived token."
        ),
    )

    cee = parser.add_argument_group("cedar-cee-mcp")
    cee.add_argument(
        "--cee-mcp-url",
        help=(
            "Check a running cedar-cee-mcp session server, e.g. http://127.0.0.1:49213. A session URL a cee-mcp tool "
            "printed (http://127.0.0.1:<port>/s/<id>) also checks that session's host page and data. Unless "
            "--skip-zap is given, ZAP scans it from a container on the host network, which Docker Desktop on "
            "macOS offers only with host networking enabled in its settings."
        ),
    )

    args = parser.parse_args(argv)
    if args.auth_password is None:
        args.auth_password = os.environ.get("CEDAR_AUTH_PASSWORD")
    if args.auth_zap and not args.auth_user:
        parser.error("--auth-zap requires --auth-user")
    if args.auth_user and not args.auth_password and not args.plan:
        parser.error("--auth-user requires --auth-password or CEDAR_AUTH_PASSWORD")
    args.cee_target = None
    if args.cee_mcp_url:
        try:
            args.cee_target = parse_cee_mcp_url(args.cee_mcp_url)
        except ValueError as exc:
            parser.error(str(exc))
    return args


def _summarize(results: list[EdgeCheckResult]) -> dict[str, int]:
    failed = sum(1 for r in results if not r.passed)
    return {"total": len(results), "passed": len(results) - failed, "failed": failed}


def _scrub_file(path: Path, secrets: list[str]) -> None:
    if not secrets or not path.is_file():
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    scrubbed = redact_text(text, secrets)
    if scrubbed != text:
        # The ZAP container writes its reports as its own user, so the file is replaced, not rewritten.
        replacement = path.with_name(f".{path.name}.scrubbed")
        replacement.write_text(scrubbed, encoding="utf-8")
        replacement.replace(path)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    frontends = args.frontend or list(FRONTEND_VHOSTS)
    apis = args.api or list(API_VHOSTS)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = args.output or (args.cedar_home / ".cedar" / "reports" / "zap-baseline" / stamp)
    cee_target: Optional[CeeMcpTarget] = args.cee_target
    edge_checks = [] if args.skip_edge or args.skip_nginx else build_edge_checks(frontends, apis)
    auth_checks = [] if args.skip_edge or not args.auth_user else build_auth_edge_checks(args.host)
    cee_checks = [] if args.skip_edge or cee_target is None else build_cee_mcp_checks(cee_target)
    all_vhosts = sorted(
        set(frontends) | set(apis) | {"auth", "artifact", "shared"} | {r.vhost for r in AUTH_API_ROUTES if args.auth_zap}
    )
    needs_token = bool(args.auth_user) and (bool(auth_checks) or (args.auth_zap and not args.skip_zap))
    secrets = [s for s in (args.auth_password,) if s]

    auth_doc = None
    if args.auth_user:
        auth_doc = {
            "user": args.auth_user,
            "passwordSupplied": bool(args.auth_password),
            "keycloakBase": args.keycloak_base,
            "realm": args.keycloak_realm,
            "clientId": args.keycloak_client,
            "tokenEndpoint": token_endpoint(args.keycloak_base, args.keycloak_realm),
            "zapAuthHeader": bool(args.auth_zap),
        }
    cee_doc = None
    if cee_target is not None:
        cee_doc = {"url": cee_target.url, "origin": cee_target.origin, "sessionChecked": bool(cee_target.session_id)}

    if args.plan:
        # No token is fetched for a plan; the replacer shows where it would go.
        scans = build_zap_scans(
            args, frontends=frontends, report_dir=report_dir, all_vhosts=all_vhosts, cee_target=cee_target, token=None
        )
        plan_doc = {
            "host": args.host,
            "port": args.port,
            "frontends": frontends,
            "apis": apis,
            "rules": str(args.rules),
            "reportDir": str(report_dir),
            "edgeCheckCount": len(edge_checks),
            "authEdgeCheckCount": len(auth_checks),
            "ceeMcpCheckCount": len(cee_checks),
            "includeAuthZap": bool(args.include_auth_zap),
            "auth": auth_doc,
            "ceeMcp": cee_doc,
            "zapTargets": [s.id for s in scans],
            "zapCommands": [
                {"id": s.id, "vhost": s.vhost, "target": s.target, "command": redact_command(s.command, secrets)}
                for s in scans
            ],
        }
        print(redact_text(json.dumps(plan_doc, indent=2), secrets))
        return 0

    token: Optional[str] = None
    if needs_token:
        try:
            token = fetch_keycloak_token(
                keycloak_base=args.keycloak_base,
                realm=args.keycloak_realm,
                client_id=args.keycloak_client,
                username=args.auth_user,
                password=args.auth_password,
                insecure_tls=args.insecure_tls,
            )
        except TokenError as exc:
            print(redact_text(str(exc), secrets), file=sys.stderr)
            return 2
        secrets.append(token)

    report_dir.mkdir(parents=True, exist_ok=True)
    # The ZAP container runs as its own user, which must be able to write its reports here.
    report_dir.chmod(0o777)
    if args.rules.is_file():
        shutil.copy2(args.rules, report_dir / args.rules.name)

    edge_kwargs = dict(host=args.host, connect_host=args.connect_host, port=args.port, insecure_tls=args.insecure_tls)
    nginx_results = run_edge_checks(edge_checks, **edge_kwargs) if edge_checks else []
    auth_results = run_edge_checks(auth_checks, token=token, secrets=secrets, **edge_kwargs) if auth_checks else []
    cee_results = run_cee_mcp_checks(cee_checks, cee_target) if cee_checks and cee_target is not None else []
    edge_results = nginx_results + auth_results + cee_results
    edge_failures = [r for r in edge_results if not r.passed]

    scans = build_zap_scans(
        args, frontends=frontends, report_dir=report_dir, all_vhosts=all_vhosts, cee_target=cee_target, token=token
    )
    zap_results = []
    for scan in scans:
        log_path = report_dir / f"zap-{scan.id}.log"
        json_report = report_dir / f"zap-{scan.id}.json"
        markdown_report = report_dir / f"zap-{scan.id}.md"
        print(f"Running OWASP ZAP baseline against {scan.target}...")
        with log_path.open("w", encoding="utf-8") as log_file:
            proc = subprocess.run(scan.command, stdout=log_file, stderr=subprocess.STDOUT, check=False)
        for path in (log_path, json_report, markdown_report):
            _scrub_file(path, secrets)
        # ZAP returns 0 on clean pass, 2 on WARN (with -I it returns 0 on WARN), 1 on FAIL, 3 on error.
        zap_results.append(
            {
                "id": scan.id,
                "vhost": scan.vhost,
                "target": scan.target,
                "authenticated": scan.authenticated,
                "exitCode": proc.returncode,
                "passed": proc.returncode == 0,
                "log": str(log_path),
                "jsonReport": str(json_report),
                "markdownReport": str(markdown_report),
            }
        )
        print(f"  {scan.id}: exit={proc.returncode} (log: {log_path})")

    summary = {
        "timestamp": stamp,
        "host": args.host,
        "port": args.port,
        "auth": auth_doc,
        "ceeMcp": cee_doc,
        "edgeSummary": _summarize(edge_results),
        "edgeSummaryByGroup": {
            "nginx": _summarize(nginx_results),
            "auth": _summarize(auth_results),
            "ceeMcp": _summarize(cee_results),
        },
        "edgeFailures": [asdict(r) for r in edge_failures],
        "edgeResults": [asdict(r) for r in edge_results],
        "zapResults": zap_results,
    }
    summary_path = report_dir / "summary.json"
    summary_path.write_text(redact_text(json.dumps(summary, indent=2), secrets) + "\n", encoding="utf-8")

    print(
        f"Edge checks: {summary['edgeSummary']['passed']}/{summary['edgeSummary']['total']} passed | "
        f"ZAP scans: {sum(1 for z in zap_results if z['passed'])}/{len(zap_results)} passed"
    )
    for f in edge_failures:
        print(redact_text(f"  [EDGE FAIL] {f.id} ({f.vhost}{f.path}) status={f.status} :: {f.detail}", secrets))
    print(f"Summary saved to {summary_path}")

    all_passed = not edge_failures and all(z["passed"] for z in zap_results)
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
