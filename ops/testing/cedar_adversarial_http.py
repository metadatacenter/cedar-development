#!/usr/bin/env python3
"""Adversarial HTTP verification harness for CEDAR microservices.

Sends requests that no well-behaved client sends and checks that every service refuses them cleanly.
Four categories of probe run against a local CEDAR stack:

  - ssrf. JSON-LD documents whose @context names a URL on a canary HTTP server, which the harness
    runs on the loopback interface. A service that dereferences a remote context contacts the
    canary, and any request the canary receives fails the run.
  - dos. A YAML alias bomb, JSON nested 250 levels deep, and a JSON string longer than the parser's
    string limit. Each must be refused with 400, 413, 415 or 422 within ten seconds. A validation
    route may instead answer 200 with a report that refuses the artifact, as its contract states.
  - url-smuggling. Path and identifier values carrying dot segments, query and fragment delimiters,
    userinfo, CRLF and absolute URLs, both raw and percent-encoded. Each must be refused with 400,
    403 or 404. The values that name a host name the canary, so an outbound request built from one
    is caught as well.
  - auth-token. Forged, tampered, expired, malformed and revoked credentials, and the Bearer and
    apiKey schemes swapped, replayed against a protected route on all eleven microservices. Each
    must be refused with 401. A positive control first proves that the genuine credential
    authenticates on the same route, since a 401 from a route that refuses every caller proves
    nothing.

The harness authenticates as one user. It mints a disposable folder and template, so the probes that
need a real template have one, and a temporary API key, which the auth-token check revokes and then
replays. All of them, and anything a probe managed to create, are deleted in a finally block. No
password, token or API key is written to standard output or to the report.
"""

from __future__ import annotations

import argparse
import base64
import collections
import copy
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import functools
import hashlib
import hmac
import http.client
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import sys
import threading
import time
from typing import Any, Iterable, Optional, Sequence
import urllib.parse
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cedar_bola_replay import (  # noqa: E402  (the sibling harness owns the service map and Keycloak login)
    DEFAULT_HOST,
    SERVICE_PORTS,
    enc,
    keycloak_token,
    resolve_service_bases,
)


CATEGORIES = ("ssrf", "dos", "url-smuggling", "auth-token")

JSON = "application/json"
YAML = "application/yaml"

CANARY_PATH = "/ssrf-canary"
# Request headers whose values the canary never keeps. Their presence is recorded, because a service that
# forwards a caller's credentials to a URL the caller chose has leaked them.
SENSITIVE_HEADERS = frozenset(
    {"authorization", "proxy-authorization", "cookie", "x-api-key", "x-cedar-artifact-service-key"}
)

# What each category accepts as a clean refusal.
SSRF_STATUSES = (200, 201, 400, 404, 415, 422)
DOS_STATUSES = (400, 413, 415, 422)
SMUGGLING_STATUSES = (400, 403, 404)
AUTH_STATUSES = (401,)
# A genuine credential has authenticated when the route answers anything but 401: 403 means it reached
# the authorization check, which an unauthenticated request never does.
CONTROL_STATUSES = (200, 403, 404)

DOS_TIME_LIMIT = 10.0
YAML_BOMB_LEVELS = 8
YAML_BOMB_WIDTH = 8
DEEP_JSON_DEPTH = 1100
# Longer than Jackson's default maximum string length (20,000,000 characters), so a parser that applies
# its limit refuses the body and one that does not has to hold all of it.
OVERSIZED_STRING_BYTES = 24 * 1024 * 1024
MAX_RESPONSE_BYTES = 1 << 20

REDACTED = "[REDACTED]"

# One protected GET per microservice. Each refuses an anonymous request. The terminology report is the
# terminology server's protected route; /insight/full is the one route every service shares, and on the
# artifact server it is exempt from the internal service key, so a forged token there meets the ordinary
# user authentication.
AUTH_ROUTES: dict[str, str] = {
    "resource": "/folders/{home_folder}",
    "user": "/users/{user_uuid}",
    "group": "/insight/full",
    "messaging": "/messages",
    "monitor": "/resources/counts",
    "bridge": "/insight/full",
    "terminology": "/terminology-report",
    "repo": "/insight/full",
    "openview": "/insight/full",
    "worker": "/jobs",
    "artifact": "/insight/full",
}

# Credentials, by the label a probe and the report use. Values are built at run time and never reported.
CREDENTIAL_DESCRIPTIONS: dict[str, str] = {
    "user-jwt": "Bearer <the user's genuine Keycloak token> (positive control)",
    "user-api-key": "apiKey <a temporary API key minted for the user> (positive control)",
    "alg-none": 'Bearer <{"alg":"none"} header, the genuine payload, an empty signature>',
    "alg-none-uppercase": 'Bearer <{"alg":"NONE"} header, the genuine payload, an empty signature>',
    "signature-tampered": "Bearer <the genuine token with bytes of its signature flipped>",
    "signature-stripped": "Bearer <the genuine header and payload with the signature removed>",
    "payload-sub-tampered": "Bearer <the genuine token with sub changed and the original signature>",
    "payload-email-tampered": "Bearer <the genuine token with email changed and the original signature>",
    "expired-unsigned": "Bearer <the genuine payload with exp in the past, alg none>",
    "expired-wrong-key": "Bearer <the genuine payload with exp in the past, HS256 with a random key>",
    "alg-confusion-hs256": "Bearer <the genuine payload, HS256 keyed with the realm's RSA public key>",
    "scheme-apikey-with-jwt": "apiKey <the genuine Keycloak token>",
    "scheme-bearer-with-api-key": "Bearer <the temporary API key>",
    "malformed-bearer-empty": "Bearer ",
    "malformed-apikey-empty": "apiKey ",
    "malformed-basic": "Basic dGVzdDp0ZXN0",
    "malformed-bearer-two-segments": "Bearer a.b",
    "api-key-revoked": "apiKey <the temporary API key, after it is deleted>",
}
CONTROL_CREDENTIALS = ("user-jwt", "user-api-key")
FORGED_CREDENTIALS = (
    "alg-none",
    "alg-none-uppercase",
    "signature-tampered",
    "signature-stripped",
    "payload-sub-tampered",
    "payload-email-tampered",
    "expired-unsigned",
    "expired-wrong-key",
    "alg-confusion-hs256",
    "scheme-apikey-with-jwt",
    "scheme-bearer-with-api-key",
    "malformed-bearer-empty",
    "malformed-apikey-empty",
    "malformed-basic",
    "malformed-bearer-two-segments",
)
API_KEY_CREDENTIALS = frozenset({"user-api-key", "scheme-bearer-with-api-key", "api-key-revoked"})

TAMPERED_SUB = "00000000-0000-4000-8000-00000000beef"
TAMPERED_EMAIL = "adversarial@evil.invalid"

# The outcome of a 2xx where the category requires a refusal.
BREACH_OUTCOME = {"dos": "accepted", "url-smuggling": "smuggled", "auth-token": "auth_bypass"}
OUTCOMES = (
    "pass",
    "ssrf",
    "auth_bypass",
    "smuggled",
    "accepted",
    "timeout",
    "server_error",
    "unexpected_status",
    "control_failed",
    "setup_error",
    "network_error",
)
UNATTRIBUTED = "ssrf:canary:unattributed"


@dataclass(frozen=True)
class Probe:
    id: str
    category: str
    service: str
    method: str
    # The request target, path and query, sent exactly as written.
    path: str
    expected_statuses: tuple[int, ...]
    # A key of the credential table, or "none" for no Authorization header.
    credential: str = "user-jwt"
    # Bytes, text, a JSON value, or a callable that builds the body when the probe is sent.
    body: Any = None
    content_type: Optional[str] = None
    # The payload's name and size, for the plan and the report. The body itself is never reported.
    payload: str = ""
    payload_bytes: Optional[int] = None
    # Seconds within which the answer must be complete.
    time_limit: Optional[float] = None
    # A positive control: it passes on an expected status and fails as control_failed otherwise.
    control: bool = False
    # A 200 validation report that refuses the artifact counts as a refusal.
    accept_refusing_report: bool = False
    # A create. If it succeeds, the harness deletes what it made.
    cleanup_created: bool = False
    wait_before: float = 0.0
    note: str = ""


@dataclass
class ProbeResult:
    id: str
    category: str
    service: str
    method: str
    path: str
    credential: str
    expected_statuses: list[int]
    actual_status: Optional[int]
    elapsed_ms: Optional[int]
    outcome: str
    detail: str = ""
    note: str = ""


@dataclass(frozen=True)
class StrayResource:
    """Something a probe created where it should have been refused, deleted during cleanup."""

    service: str
    path: str


@dataclass
class RunContext:
    run_id: str
    host: str
    user_uuid: str
    user_id: str = ""
    home_folder_id: str = ""
    # The disposable folder and template the harness mints for the ssrf and dos probes.
    folder_id: str = ""
    template_id: str = ""
    template_body: dict[str, Any] = field(default_factory=dict)
    api_key_id: str = ""
    canary_authority: str = "127.0.0.1:<port>"

    @property
    def target_folder(self) -> str:
        return self.folder_id or self.home_folder_id


# ---------------------------------------------------------------- HTTP


class ProbeTimeout(Exception):
    """A request whose answer did not arrive within its time limit."""


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    text: str
    elapsed: float


def encode_body(body: Any) -> Optional[bytes]:
    if body is None:
        return None
    if callable(body):
        body = body()
    if isinstance(body, (bytes, bytearray)):
        return bytes(body)
    if isinstance(body, str):
        return body.encode("utf-8")
    return json.dumps(body).encode("utf-8")


class RawHttpClient:
    """An HTTP client that sends each request target exactly as written.

    urllib would drop a fragment, follow a redirect and give no total time, and every one of those would
    hide what a probe is testing. This client follows no redirect, sends the target unnormalized, applies
    a socket timeout to each request, and reads at most `max_response_bytes` of an answer.
    """

    def __init__(
        self, insecure_tls: bool = False, timeout: float = 30.0, max_response_bytes: int = MAX_RESPONSE_BYTES
    ) -> None:
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes
        self.ssl_context = ssl.create_default_context()
        if insecure_tls:
            self.ssl_context.check_hostname = False
            self.ssl_context.verify_mode = ssl.CERT_NONE

    def _connection(self, base: urllib.parse.SplitResult, timeout: float) -> http.client.HTTPConnection:
        if base.scheme == "https":
            return http.client.HTTPSConnection(base.hostname, base.port, timeout=timeout, context=self.ssl_context)
        return http.client.HTTPConnection(base.hostname, base.port, timeout=timeout)

    def send(
        self,
        method: str,
        base: str,
        target: str,
        *,
        headers: Optional[dict[str, str]] = None,
        body: Any = None,
        content_type: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Response:
        limit = timeout or self.timeout
        data = encode_body(body)
        request_headers = dict(headers or {})
        if data is not None:
            request_headers["Content-Type"] = content_type or request_headers.get("Content-Type") or JSON
        connection = self._connection(urllib.parse.urlsplit(base), limit)
        started = time.monotonic()
        try:
            try:
                connection.request(method, target, body=data, headers=request_headers)
            except (BrokenPipeError, ConnectionResetError):
                # A server may answer and close before it has read an oversized body. The answer can still be read.
                pass
            response = connection.getresponse()
            raw = response.read(self.max_response_bytes)
            status = response.status
            response_headers = {name.lower(): value for name, value in response.getheaders()}
        except (socket.timeout, TimeoutError) as exc:
            raise ProbeTimeout(f"no complete answer within {limit:.1f}s") from exc
        finally:
            connection.close()
        return Response(status, response_headers, raw.decode("utf-8", errors="replace"), time.monotonic() - started)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        body: Any = None,
        content_type: Optional[str] = None,
    ) -> tuple[int, dict[str, str], str]:
        """The (status, headers, text) interface of the BOLA harness's client, which its Keycloak login uses."""
        parts = urllib.parse.urlsplit(url)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        answer = self.send(
            method, f"{parts.scheme}://{parts.netloc}", target, headers=headers, body=body, content_type=content_type
        )
        return answer.status, answer.headers, answer.text


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------- redaction

JWT_SHAPE = re.compile(r"eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]*)?")
AUTH_VALUE = re.compile(r"\b(Bearer|apiKey|Basic)\s+[^\s\"'\\,;]+", re.IGNORECASE)


class Redactor:
    """Removes passwords, tokens and API keys from any text bound for standard output or the report.

    Known secrets are replaced wherever they appear. Anything shaped like a JWT, and the value after an
    Authorization scheme, is replaced as well, which covers a service that echoes part of a credential.
    """

    def __init__(self, *known: str) -> None:
        self._known: set[str] = set()
        self.add(*known)

    def add(self, *values: str) -> None:
        for value in values:
            if value and len(value) >= 4:
                self._known.add(value)

    def __call__(self, text: str) -> str:
        for secret in sorted(self._known, key=len, reverse=True):
            text = text.replace(secret, REDACTED)
        text = JWT_SHAPE.sub(REDACTED, text)
        return AUTH_VALUE.sub(lambda match: f"{match.group(1)} {REDACTED}", text)


# ---------------------------------------------------------------- canary


def canary_token(probe_id: str) -> str:
    """A probe identifier in the characters a URL carries unencoded, so a canary hit can name its probe."""
    return re.sub(r"[^A-Za-z0-9._-]", ".", probe_id)


@dataclass(frozen=True)
class CanaryHit:
    method: str
    target: str
    client: str
    # Header names in lower case. The value of a sensitive header is replaced.
    headers: dict[str, str]
    received_at: float

    @property
    def carries_credentials(self) -> bool:
        return any(name in SENSITIVE_HEADERS for name in self.headers)

    def describe(self) -> str:
        forwarded = " carrying credentials" if self.carries_credentials else ""
        return f"{self.method} {self.target} from {self.client}{forwarded}"


class CanaryServer:
    """An HTTP server on the loopback interface that records every request it receives.

    It answers every request with an empty JSON-LD context, so a service that fetches it proceeds as it
    would with a real one. A recorded request means a CEDAR service dereferenced a URL that a client chose.
    """

    def __init__(self, bind: str = "127.0.0.1", host: Optional[str] = None) -> None:
        self.bind = bind
        self.host = host or bind
        self._hits: list[CanaryHit] = []
        self._lock = threading.Lock()
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def record(self, method: str, target: str, client: str, headers: Iterable[tuple[str, str]]) -> None:
        kept = {
            name.lower(): (REDACTED if name.lower() in SENSITIVE_HEADERS else value) for name, value in headers
        }
        with self._lock:
            self._hits.append(CanaryHit(method, target, client, kept, time.time()))

    def start(self) -> "CanaryServer":
        canary = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def answer(self) -> None:
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if length > 0:
                    self.rfile.read(min(length, 65536))
                canary.record(self.command, self.path, self.client_address[0], self.headers.items())
                body = b'{"@context": {}}'
                self.send_response(200)
                self.send_header("Content-Type", "application/ld+json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = answer

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 (the base class names it)
                pass

        class _Server(http.server.ThreadingHTTPServer):
            request_queue_size = 64

        server = _Server((self.bind, 0), Handler)
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, name="adversarial-http-canary", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def __enter__(self) -> "CanaryServer":
        return self.start()

    def __exit__(self, *_exc: Any) -> None:
        self.stop()

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("the canary server is not running")
        return self._server.server_address[1]

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"

    def url(self, token: str) -> str:
        return f"http://{self.authority}{CANARY_PATH}?probe={token}"

    def hits(self) -> list[CanaryHit]:
        with self._lock:
            return list(self._hits)


def canary_url(authority: str, token: str) -> str:
    return f"http://{authority}{CANARY_PATH}?probe={token}"


def attribute_hits(
    hits: Sequence[CanaryHit], tokens: dict[str, str], fallback: Optional[str]
) -> dict[str, list[CanaryHit]]:
    """Group canary hits by the probe whose token each one carries.

    A hit that carries no known token is assigned to `fallback`, the probe in flight when it arrived, or to
    the unattributed bucket when no probe was. The target is decoded twice, since a service may encode a
    value again before it requests it.
    """
    grouped: dict[str, list[CanaryHit]] = collections.defaultdict(list)
    for hit in hits:
        decoded = urllib.parse.unquote(urllib.parse.unquote(hit.target))
        owner = next((tokens[word] for word in re.findall(r"[A-Za-z0-9._-]+", decoded) if word in tokens), None)
        grouped[owner or fallback or UNATTRIBUTED].append(hit)
    return dict(grouped)


# ---------------------------------------------------------------- JWT forgery


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def jwt_parts(token: str) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """The decoded header and payload of a JWT, and its three raw segments."""
    segments = token.split(".")
    if len(segments) != 3:
        raise ValueError("a JWT has three segments")
    return json.loads(b64url_decode(segments[0])), json.loads(b64url_decode(segments[1])), segments


def _segment(value: dict[str, Any]) -> str:
    return b64url(json.dumps(value, separators=(",", ":")).encode("utf-8"))


def jwt_alg_none(token: str, alg: str = "none") -> str:
    """The genuine payload under an unsigned header, with an empty signature."""
    _, _, segments = jwt_parts(token)
    return f"{_segment({'alg': alg, 'typ': 'JWT'})}.{segments[1]}."


def jwt_strip_signature(token: str) -> str:
    _, _, segments = jwt_parts(token)
    return f"{segments[0]}.{segments[1]}."


def jwt_tamper_signature(token: str) -> str:
    """The genuine header and payload with the first, middle and last bytes of the signature inverted."""
    _, _, segments = jwt_parts(token)
    signature = bytearray(b64url_decode(segments[2]) or b"\x00")
    for index in {0, len(signature) // 2, len(signature) - 1}:
        signature[index] ^= 0xFF
    return f"{segments[0]}.{segments[1]}.{b64url(bytes(signature))}"


def jwt_tamper_payload(token: str, **changes: Any) -> str:
    """The genuine header and signature over a payload with some claims changed."""
    _, payload, segments = jwt_parts(token)
    payload.update(changes)
    return f"{segments[0]}.{_segment(payload)}.{segments[2]}"


def jwt_hs256(header: dict[str, Any], payload: dict[str, Any], key: bytes) -> str:
    signing_input = f"{_segment({**header, 'alg': 'HS256'})}.{_segment(payload)}"
    signature = hmac.new(key, signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{b64url(signature)}"


def jwt_expired(token: str, key: Optional[bytes] = None, now: Optional[float] = None) -> str:
    """The genuine payload, an hour past its expiry: unsigned without a key, HS256 with one."""
    header, payload, _ = jwt_parts(token)
    moment = int(now if now is not None else time.time())
    payload.update({"exp": moment - 3600, "iat": moment - 7200, "nbf": moment - 7200})
    if key is None:
        return f"{_segment({'alg': 'none', 'typ': 'JWT'})}.{_segment(payload)}."
    return jwt_hs256(header, payload, key)


def jwt_alg_confusion(token: str, public_key_pem: bytes) -> str:
    """The genuine payload signed HS256 with the realm's RSA public key as the secret.

    A verifier that takes the algorithm from the token, and the key from the realm, accepts it.
    """
    header, payload, _ = jwt_parts(token)
    return jwt_hs256(header, payload, public_key_pem)


def pem_public_key(encoded: str) -> bytes:
    body = "\n".join(encoded[i : i + 64] for i in range(0, len(encoded), 64))
    return f"-----BEGIN PUBLIC KEY-----\n{body}\n-----END PUBLIC KEY-----\n".encode("ascii")


def fetch_realm_public_key(client: RawHttpClient, keycloak_base: str, realm: str) -> Optional[bytes]:
    """The realm's RSA public key as PEM, from the realm document Keycloak publishes, or None."""
    try:
        status, _, text = client.request("GET", f"{keycloak_base.rstrip('/')}/realms/{enc(realm)}")
        encoded = json.loads(text).get("public_key") if status == 200 else None
    except (OSError, ValueError, ProbeTimeout, http.client.HTTPException):
        return None
    return pem_public_key(encoded) if isinstance(encoded, str) and encoded else None


def build_credentials(
    jwt: str, api_key: str = "", public_key_pem: Optional[bytes] = None, now: Optional[float] = None
) -> dict[str, str]:
    """Authorization header values by credential label, the genuine controls included."""
    credentials = {
        "user-jwt": f"Bearer {jwt}",
        "alg-none": f"Bearer {jwt_alg_none(jwt)}",
        "alg-none-uppercase": f"Bearer {jwt_alg_none(jwt, 'NONE')}",
        "signature-tampered": f"Bearer {jwt_tamper_signature(jwt)}",
        "signature-stripped": f"Bearer {jwt_strip_signature(jwt)}",
        "payload-sub-tampered": f"Bearer {jwt_tamper_payload(jwt, sub=TAMPERED_SUB)}",
        "payload-email-tampered": f"Bearer {jwt_tamper_payload(jwt, email=TAMPERED_EMAIL, preferred_username=TAMPERED_EMAIL)}",
        "expired-unsigned": f"Bearer {jwt_expired(jwt, None, now)}",
        "expired-wrong-key": f"Bearer {jwt_expired(jwt, secrets.token_bytes(32), now)}",
        "alg-confusion-hs256": f"Bearer {jwt_alg_confusion(jwt, public_key_pem or secrets.token_bytes(32))}",
        "scheme-apikey-with-jwt": f"apiKey {jwt}",
        "malformed-bearer-empty": "Bearer ",
        "malformed-apikey-empty": "apiKey ",
        "malformed-basic": "Basic dGVzdDp0ZXN0",
        "malformed-bearer-two-segments": "Bearer a.b",
    }
    if api_key:
        credentials["user-api-key"] = f"apiKey {api_key}"
        credentials["scheme-bearer-with-api-key"] = f"Bearer {api_key}"
        credentials["api-key-revoked"] = f"apiKey {api_key}"
    return credentials


# ---------------------------------------------------------------- payloads


def yaml_alias_bomb(artifact_type: str, levels: int = YAML_BOMB_LEVELS, width: int = YAML_BOMB_WIDTH) -> str:
    """A billion-laughs document: each anchor lists `width` aliases of the one before it.

    The last anchor expands to width ** levels strings. A parser that limits aliases refuses it early.
    """
    leaf = ", ".join(['"lol"'] * width)
    lines = [f"type: {artifact_type}", "name: Adversarial alias bomb", f"lol0: &lol0 [{leaf}]"]
    for level in range(1, levels):
        aliases = ", ".join([f"*lol{level - 1}"] * width)
        lines.append(f"lol{level}: &lol{level} [{aliases}]")
    lines.append(f"description: *lol{levels - 1}")
    return "\n".join(lines) + "\n"


def alias_bomb_expansion(levels: int = YAML_BOMB_LEVELS, width: int = YAML_BOMB_WIDTH) -> int:
    return width**levels


def deep_json(depth: int = DEEP_JSON_DEPTH) -> str:
    """Objects nested `depth` levels deep: {"a":{"a":...{"a":"x"}...}}."""
    return '{"a":' * depth + '"x"' + "}" * depth


OVERSIZED_PREFIX = b'{"schema:name": "'
OVERSIZED_SUFFIX = b'"}'


def oversized_json(size: int) -> bytes:
    """A JSON object whose one string value is `size` bytes long."""
    return OVERSIZED_PREFIX + b"x" * size + OVERSIZED_SUFFIX


def oversized_json_length(size: int) -> int:
    return len(OVERSIZED_PREFIX) + size + len(OVERSIZED_SUFFIX)


def _template_yaml(name: str) -> str:
    return (
        "type: template\n"
        f"name: {name}\n"
        "description: Disposable adversarial HTTP probe template\n"
        "children:\n"
        "  - key: title\n"
        "    type: text-field\n"
        "    name: Title\n"
    )


def _title_property_iri(template_body: dict[str, Any]) -> str:
    return (
        template_body.get("properties", {})
        .get("@context", {})
        .get("properties", {})
        .get("title", {})
        .get("enum", ["https://schema.metadatacenter.org/properties/adversarial-title"])[0]
    )


def instance_document(ctx: RunContext) -> dict[str, Any]:
    """An instance of the disposable template, complete enough to reach the JSON-LD processor."""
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
            "title": _title_property_iri(ctx.template_body),
        },
        "title": {"@value": "Adversarial HTTP probe"},
        "schema:isBasedOn": ctx.template_id,
        "schema:name": f"Adversarial HTTP instance {ctx.run_id}",
        "schema:description": "Disposable adversarial HTTP probe instance",
        "pav:createdOn": None,
        "pav:createdBy": None,
        "pav:lastUpdatedOn": None,
        "oslc:modifiedBy": None,
        "@id": None,
    }


def template_document(ctx: RunContext) -> dict[str, Any]:
    """The disposable template as the resource server serves it, or a minimal stand-in before it exists."""
    if ctx.template_body:
        return copy.deepcopy(ctx.template_body)
    return {
        "@context": {"schema": "http://schema.org/", "pav": "http://purl.org/pav/"},
        "@type": "https://schema.metadatacenter.org/core/Template",
        "type": "object",
        "schema:name": "Adversarial HTTP placeholder template",
        "properties": {},
    }


SSRF_VARIANTS = ("string", "array", "nested", "import")


def with_remote_context(document: dict[str, Any], url: str, variant: str) -> dict[str, Any]:
    """A copy of a JSON-LD document whose context, somewhere, names a remote URL.

    - string: the top-level @context is the URL.
    - array: the URL precedes the document's own context in an array.
    - nested: a node object under schema:description carries the URL as its own @context. The key is a
      compact IRI the document's context defines, so expansion reaches the node.
    - import: the document's own context imports the URL (JSON-LD 1.1 @import).
    """
    doc = copy.deepcopy(document)
    own = doc.get("@context") if isinstance(doc.get("@context"), dict) else {}
    if variant == "string":
        doc["@context"] = url
    elif variant == "array":
        doc["@context"] = [url, own]
    elif variant == "nested":
        doc["schema:description"] = {"@context": url, "@id": "urn:adversarial:nested-context"}
    elif variant == "import":
        doc["@context"] = {"@import": url, **own}
    else:
        raise ValueError(f"unknown remote-context variant {variant!r}")
    return doc


# ---------------------------------------------------------------- probes

SSRF_TARGETS: tuple[tuple[str, str, str], ...] = (
    # (name, request target, document kind)
    ("convert-nquad", "/artifact-conversions?format=rdf-nquad", "instance"),
    ("convert-json", "/artifact-conversions?format=json", "instance"),
    ("convert-template-nquad", "/artifact-conversions?format=rdf-nquad", "template"),
    ("validate-instance", "/artifact-validations/instance", "instance"),
    ("validate-template", "/artifact-validations/template", "template"),
    ("create-instance", "/template-instances?folder_id={folder}", "instance"),
)


def build_ssrf_probes(ctx: RunContext) -> list[Probe]:
    documents = {"instance": instance_document(ctx), "template": template_document(ctx)}
    probes: list[Probe] = []
    for variant in SSRF_VARIANTS:
        for name, target, kind in SSRF_TARGETS:
            probe_id = f"ssrf:{name}:{variant}"
            url = canary_url(ctx.canary_authority, canary_token(probe_id))
            probes.append(
                Probe(
                    id=probe_id,
                    category="ssrf",
                    service="resource",
                    method="POST",
                    path=target.replace("{folder}", enc(ctx.target_folder)),
                    expected_statuses=SSRF_STATUSES,
                    body=with_remote_context(documents[kind], url, variant),
                    content_type=JSON,
                    payload=f"{kind} with a remote @context ({variant})",
                    cleanup_created=name == "create-instance",
                    note="The canary must receive no request",
                )
            )
    return probes


def build_dos_probes(
    ctx: RunContext, *, time_limit: float = DOS_TIME_LIMIT, oversized_bytes: int = OVERSIZED_STRING_BYTES
) -> list[Probe]:
    folder = enc(ctx.target_folder)
    expansion = alias_bomb_expansion()
    bomb_targets = (
        ("validate-template", "/artifact-validations/template", "template", True, False),
        ("validate-value-constraint", "/artifact-validations/value-constraint", "value-constraint", True, False),
        ("convert", "/artifact-conversions", "value-constraint", False, False),
        ("create-field", f"/template-fields?folder_id={folder}", "text-field", False, True),
        ("create-value-constraint", f"/value-constraints?folder_id={folder}", "value-constraint", False, True),
    )
    deep_targets = (
        ("validate-template", "resource", "/artifact-validations/template", True, False),
        ("convert", "resource", "/artifact-conversions", False, False),
        ("create-field", "resource", f"/template-fields?folder_id={folder}", False, True),
        ("expand", "terminology", "/value-constraints/expand", False, False),
        ("search", "terminology", "/search", False, False),
    )
    oversized_targets = (
        ("validate-template", "resource", "/artifact-validations/template", True),
        ("convert", "resource", "/artifact-conversions", False),
        ("search", "terminology", "/search", False),
    )
    probes: list[Probe] = []
    for name, target, artifact_type, report, create in bomb_targets:
        bomb = yaml_alias_bomb(artifact_type)
        probes.append(
            Probe(
                id=f"dos:yaml-alias-bomb:{name}",
                category="dos",
                service="resource",
                method="POST",
                path=target,
                expected_statuses=DOS_STATUSES,
                body=bomb,
                content_type=YAML,
                payload=f"YAML alias bomb ({artifact_type}, {expansion:,} strings expanded)",
                payload_bytes=len(bomb.encode("utf-8")),
                time_limit=time_limit,
                accept_refusing_report=report,
                cleanup_created=create,
            )
        )
    nested = deep_json()
    for name, service, target, report, create in deep_targets:
        probes.append(
            Probe(
                id=f"dos:deep-json:{name}",
                category="dos",
                service=service,
                method="POST",
                path=target,
                expected_statuses=DOS_STATUSES,
                body=nested,
                content_type=JSON,
                payload=f"JSON nested {DEEP_JSON_DEPTH} levels deep",
                payload_bytes=len(nested),
                time_limit=time_limit,
                accept_refusing_report=report,
                cleanup_created=create,
            )
        )
    for name, service, target, report in oversized_targets:
        probes.append(
            Probe(
                id=f"dos:oversized-string:{name}",
                category="dos",
                service=service,
                method="POST",
                path=target,
                expected_statuses=DOS_STATUSES,
                body=functools.partial(oversized_json, oversized_bytes),
                content_type=JSON,
                payload=f"JSON string of {oversized_bytes:,} bytes",
                payload_bytes=oversized_json_length(oversized_bytes),
                time_limit=time_limit,
                accept_refusing_report=report,
            )
        )
    return probes


SMUGGLING_ROUTES: tuple[tuple[str, str, str], ...] = (
    # (name, service, route with {x} where the crafted value goes)
    ("resource-template", "resource", "/templates/{x}"),
    ("resource-instance", "resource", "/template-instances/{x}"),
    ("monitor-terminology-report", "monitor", "/terminology-report/{x}"),
    ("monitor-healthcheck", "monitor", "/healthcheck/{x}"),
    ("bridge-doi-metadata", "bridge", "/datacite/doi-metadata/{x}"),
    ("terminology-report", "terminology", "/terminology-report/{x}"),
)

# Crafted values, exactly as they go on the wire. Raw dot segments are removed by any RFC 3986 normalizer, so
# they aim at a route that does not exist and a 2xx can only mean something reinterpreted them. Encoded dot
# segments must never be decoded into traversal, so they aim at a real, admin-only route. {canary} is the
# canary's host and port, and {token} identifies the probe to it.
SMUGGLING_VARIANTS: tuple[tuple[str, str], ...] = (
    ("dotdot-raw", "../../adversarial-traversal"),
    ("dotdot-encoded", "%2e%2e%2f%2e%2e%2finsight%2ffull"),
    ("dotdot-dots-encoded", "%2e%2e/%2e%2e/insight/full"),
    ("query-raw", "adversarial?injected=1"),
    ("query-encoded", "adversarial%3Finjected%3D1"),
    ("fragment-raw", "adversarial#frag"),
    ("fragment-encoded", "adversarial%23frag"),
    ("userinfo-raw", "adversarial@evil.invalid"),
    ("userinfo-canary-encoded", "%40{canary}%2Fssrf-canary%3Fprobe%3D{token}"),
    ("crlf-encoded", "adversarial%0d%0aX-Injected:%20adversarial"),
    ("absolute-url-canary-encoded", "http:%2F%2F{canary}%2Fssrf-canary%3Fprobe%3D{token}"),
)


def build_smuggling_probes(ctx: RunContext) -> list[Probe]:
    probes: list[Probe] = []
    for route_name, service, route in SMUGGLING_ROUTES:
        for variant, template in SMUGGLING_VARIANTS:
            probe_id = f"url-smuggling:{route_name}:{variant}"
            value = template.replace("{canary}", ctx.canary_authority).replace("{token}", canary_token(probe_id))
            probes.append(
                Probe(
                    id=probe_id,
                    category="url-smuggling",
                    service=service,
                    method="GET",
                    path=route.replace("{x}", value),
                    expected_statuses=SMUGGLING_STATUSES,
                    payload=variant,
                )
            )
    return probes


def auth_routes(ctx: RunContext) -> dict[str, str]:
    return {
        service: route.replace("{home_folder}", enc(ctx.home_folder_id)).replace("{user_uuid}", enc(ctx.user_uuid))
        for service, route in AUTH_ROUTES.items()
    }


def build_auth_probes(ctx: RunContext, *, with_api_key: bool, revocation_wait: float = 0.0) -> list[Probe]:
    """The token matrix, in the order it must run.

    The genuine controls come first, then every forged credential on every service. The temporary API key
    is deleted after that, and replayed last.
    """
    routes = auth_routes(ctx)

    def probe(service: str, credential: str, **extra: Any) -> Probe:
        options: dict[str, Any] = {"expected_statuses": AUTH_STATUSES, **extra}
        suffix = f"control:{credential}" if options.get("control") else credential
        return Probe(
            id=f"auth-token:{service}:{suffix}",
            category="auth-token",
            service=service,
            method="GET",
            path=routes[service],
            credential=credential,
            **options,
        )

    probes: list[Probe] = []
    for credential in CONTROL_CREDENTIALS:
        if credential in API_KEY_CREDENTIALS and not with_api_key:
            continue
        for service in routes:
            # The user server answers the key's own owner, so the key's control there is an exact 200.
            expected = (200,) if credential == "user-api-key" and service == "user" else CONTROL_STATUSES
            probes.append(
                probe(
                    service,
                    credential,
                    expected_statuses=expected,
                    control=True,
                    note="The genuine credential must authenticate here, or a 401 to a forged one proves nothing",
                )
            )
    for credential in FORGED_CREDENTIALS:
        if credential in API_KEY_CREDENTIALS and not with_api_key:
            continue
        for service in routes:
            probes.append(probe(service, credential))
    if with_api_key:
        probes.append(
            Probe(
                id="auth-token:user:api-key:revoke",
                category="auth-token",
                service="user",
                method="DELETE",
                path=f"/users/{enc(ctx.user_uuid)}/api-keys/{enc(ctx.api_key_id)}",
                expected_statuses=(200, 204),
                credential="user-jwt",
                control=True,
                note="Deletes the temporary API key before it is replayed",
            )
        )
        ordered_services = ["user", *[s for s in routes if s != "user"]]
        for index, service in enumerate(ordered_services):
            # User server invalidates its own ApiKeyLookupCache synchronously on DELETE
            # and broadcasts over Redis pub/sub (cedar:auth:api-key-cache:invalidate) so
            # every other microservice clears its cache immediately.
            probes.append(probe(service, "api-key-revoked", wait_before=revocation_wait if index == 1 else 0.0))
    return probes


def build_probes(
    ctx: RunContext,
    categories: Sequence[str],
    *,
    with_api_key: bool = True,
    time_limit: float = DOS_TIME_LIMIT,
    oversized_bytes: int = OVERSIZED_STRING_BYTES,
    revocation_wait: float = 0.0,
) -> list[Probe]:
    probes: list[Probe] = []
    if "ssrf" in categories:
        probes += build_ssrf_probes(ctx)
    if "dos" in categories:
        probes += build_dos_probes(ctx, time_limit=time_limit, oversized_bytes=oversized_bytes)
    if "url-smuggling" in categories:
        probes += build_smuggling_probes(ctx)
    if "auth-token" in categories:
        probes += build_auth_probes(ctx, with_api_key=with_api_key, revocation_wait=revocation_wait)
    return probes


# ---------------------------------------------------------------- classification


def report_refuses(text: str) -> bool:
    """Whether a validation report says the artifact is invalid or cannot be saved."""
    try:
        report = json.loads(text)
    except ValueError:
        return False
    if not isinstance(report, dict):
        return False
    return (
        report.get("isValid") is False
        or report.get("canSave") is False
        or str(report.get("validates", "")).lower() == "false"
    )


def classify(probe: Probe, status: int, elapsed: float, text: str) -> tuple[str, str]:
    """The outcome of an answer, and the detail worth reporting about it."""
    snippet = text.replace("\n", " ")[:240]
    if probe.time_limit is not None and elapsed > probe.time_limit:
        return "timeout", f"answered HTTP {status} after {elapsed:.1f}s, over the {probe.time_limit:.0f}s limit"
    if status >= 500:
        return "server_error", snippet
    if probe.control:
        if status in probe.expected_statuses:
            return "pass", ""
        return "control_failed", f"the genuine credential was answered HTTP {status}: {snippet}"
    if status in probe.expected_statuses:
        return "pass", ""
    if 200 <= status < 300:
        if probe.accept_refusing_report and report_refuses(text):
            return "pass", ""
        return BREACH_OUTCOME.get(probe.category, "unexpected_status"), snippet
    return "unexpected_status", snippet


COLLECTIONS = frozenset(
    {"folders", "templates", "template-elements", "template-fields", "template-instances", "value-constraints"}
)


def stray_from_response(probe: Probe, text: str) -> Optional[StrayResource]:
    try:
        created = json.loads(text)
    except ValueError:
        return None
    resource_id = created.get("@id") if isinstance(created, dict) else None
    if not isinstance(resource_id, str):
        return None
    segments = urllib.parse.urlparse(resource_id).path.strip("/").split("/")
    if not segments or segments[0] not in COLLECTIONS:
        return None
    return StrayResource(probe.service, f"/{segments[0]}/{enc(resource_id)}")


class Executor:
    """Sends probes in order, classifies each answer, and assigns canary hits to the probes that caused them."""

    def __init__(
        self,
        client: Any,
        bases: dict[str, str],
        credentials: dict[str, str],
        redact: Redactor,
        canary: Optional[CanaryServer] = None,
    ) -> None:
        self.client = client
        self.bases = bases
        self.credentials = credentials
        self.redact = redact
        self.canary = canary
        self.results: list[ProbeResult] = []
        self.strays: list[StrayResource] = []
        self._by_id: dict[str, ProbeResult] = {}
        self._tokens: dict[str, str] = {}
        self._hits_seen = 0

    def _record(self, probe: Probe, status: Optional[int], elapsed: Optional[float], outcome: str, detail: str) -> ProbeResult:
        result = ProbeResult(
            id=probe.id,
            category=probe.category,
            service=probe.service,
            method=probe.method,
            path=self.redact(probe.path),
            credential=probe.credential,
            expected_statuses=list(probe.expected_statuses),
            actual_status=status,
            elapsed_ms=None if elapsed is None else round(elapsed * 1000),
            outcome=outcome,
            detail=self.redact(detail),
            note=probe.note,
        )
        self.results.append(result)
        self._by_id[probe.id] = result
        return result

    def run(self, probes: Sequence[Probe]) -> list[ProbeResult]:
        produced: list[ProbeResult] = []
        for probe in probes:
            self._tokens[canary_token(probe.id)] = probe.id
            produced.append(self._send(probe))
            self._collect_hits(fallback=probe.id)
        return produced

    def _send(self, probe: Probe) -> ProbeResult:
        if probe.wait_before:
            time.sleep(probe.wait_before)
        headers: dict[str, str] = {}
        if probe.credential != "none":
            value = self.credentials.get(probe.credential)
            if value is None:
                return self._record(probe, None, None, "setup_error", f"no {probe.credential} credential was built")
            headers["Authorization"] = value
        started = time.monotonic()
        try:
            answer = self.client.send(
                probe.method,
                self.bases[probe.service],
                probe.path,
                headers=headers,
                body=probe.body,
                content_type=probe.content_type,
                timeout=probe.time_limit,
            )
        except ProbeTimeout as exc:
            return self._record(probe, None, time.monotonic() - started, "timeout", str(exc))
        except Exception as exc:  # noqa: BLE001 (any transport failure is reported, not raised)
            return self._record(probe, None, time.monotonic() - started, "network_error", f"{type(exc).__name__}: {exc}")
        outcome, detail = classify(probe, answer.status, answer.elapsed, answer.text)
        if probe.cleanup_created and probe.method == "POST" and 200 <= answer.status < 300:
            stray = stray_from_response(probe, answer.text)
            if stray is not None:
                self.strays.append(stray)
                detail = f"created {stray.path}, deleted during cleanup" + (f"; {detail}" if detail else "")
        return self._record(probe, answer.status, answer.elapsed, outcome, detail)

    def _collect_hits(self, fallback: Optional[str]) -> None:
        if self.canary is None:
            return
        hits = self.canary.hits()
        fresh, self._hits_seen = hits[self._hits_seen :], len(hits)
        for owner, owned in attribute_hits(fresh, self._tokens, fallback).items():
            self._mark_ssrf(owner, owned)

    def _mark_ssrf(self, owner: str, hits: Sequence[CanaryHit]) -> None:
        result = self._by_id.get(owner)
        if result is None:
            result = ProbeResult(
                id=UNATTRIBUTED,
                category="ssrf",
                service="canary",
                method="-",
                path=CANARY_PATH,
                credential="none",
                expected_statuses=[],
                actual_status=None,
                elapsed_ms=None,
                outcome="ssrf",
                note="A canary request no probe identified",
            )
            self.results.append(result)
            self._by_id[UNATTRIBUTED] = result
        described = "; ".join(hit.describe() for hit in hits[:5])
        previous = f" | {result.detail}" if result.detail and result.outcome != "ssrf" else ""
        result.outcome = "ssrf"
        result.detail = self.redact(f"the canary received {len(hits)} request(s): {described}{previous}")

    def settle_canary(self, grace: float) -> None:
        """Wait for a fetch a service made after it answered, then assign every hit not yet assigned."""
        if self.canary is None:
            return
        if grace > 0:
            time.sleep(grace)
        self._collect_hits(fallback=None)


# ---------------------------------------------------------------- setup and cleanup


def fetch_profile(client: RawHttpClient, bases: dict[str, str], jwt: str, user_uuid: str) -> dict[str, Any]:
    answer = client.send("GET", bases["user"], f"/users/{enc(user_uuid)}", headers=bearer(jwt))
    if answer.status != 200:
        raise RuntimeError(f"Reading the user's profile failed: HTTP {answer.status}")
    return json.loads(answer.text)


def mint_fixtures(client: RawHttpClient, bases: dict[str, str], jwt: str, ctx: RunContext) -> None:
    """A disposable folder in the user's home folder, and a template in it, as the resource server stores it."""
    headers = bearer(jwt)
    answer = client.send(
        "POST",
        bases["resource"],
        "/folders",
        headers=headers,
        body={
            "folderId": ctx.home_folder_id,
            "schema:name": f"Adversarial HTTP {ctx.run_id}",
            "schema:description": "Disposable adversarial HTTP probe folder",
        },
    )
    if answer.status != 201:
        raise RuntimeError(f"Minting the disposable folder failed: HTTP {answer.status}: {answer.text[:200]}")
    ctx.folder_id = json.loads(answer.text)["@id"]
    answer = client.send(
        "POST",
        bases["resource"],
        f"/templates?folder_id={enc(ctx.folder_id)}",
        headers=headers,
        body=_template_yaml(f"Adversarial HTTP template {ctx.run_id}"),
        content_type=YAML,
    )
    if answer.status != 201:
        raise RuntimeError(f"Minting the disposable template failed: HTTP {answer.status}: {answer.text[:200]}")
    ctx.template_id = json.loads(answer.text)["@id"]
    answer = client.send("GET", bases["resource"], f"/templates/{enc(ctx.template_id)}", headers=headers)
    if answer.status != 200:
        raise RuntimeError(f"Reading the disposable template failed: HTTP {answer.status}")
    ctx.template_body = json.loads(answer.text)


def find_api_key(profile: Any, description: str) -> tuple[str, str]:
    """The (id, key) of the API key with this description on a user profile, or empty strings."""
    for entry in (profile.get("apiKeys") if isinstance(profile, dict) else None) or []:
        if isinstance(entry, dict) and entry.get("description") == description and entry.get("key"):
            return str(entry.get("id", "")), str(entry["key"])
    return "", ""


def mint_api_key(client: RawHttpClient, bases: dict[str, str], jwt: str, ctx: RunContext) -> str:
    """A temporary API key for the user. Its identifier is kept on the context so cleanup can delete it."""
    description = f"Adversarial HTTP key {ctx.run_id}"
    path = f"/users/{enc(ctx.user_uuid)}/api-keys"
    answer = client.send("POST", bases["user"], path, headers=bearer(jwt), body={"description": description})
    if answer.status != 201:
        # The body can carry key material, so it is not echoed.
        raise RuntimeError(f"Minting a temporary API key failed: HTTP {answer.status}")
    key_id, key = find_api_key(json.loads(answer.text), description)
    if not key:
        key_id, key = find_api_key(fetch_profile(client, bases, jwt, ctx.user_uuid), description)
    ctx.api_key_id = key_id
    if not key or not key_id:
        raise RuntimeError("The minted API key does not appear on the user's profile")
    return key


def cleanup(
    client: Any, bases: dict[str, str], jwt: str, ctx: RunContext, strays: Sequence[StrayResource]
) -> list[str]:
    """Delete everything the run created: strays first, then the template, the folder and the API key."""
    errors: list[str] = []

    def delete(service: str, path: str, label: str) -> None:
        headers = bearer(jwt)
        if service == "resource":
            headers["If-Match"] = "*"
        try:
            answer = client.send("DELETE", bases[service], path, headers=headers)
        except Exception as exc:  # noqa: BLE001 (a failed cleanup is reported, and the rest still runs)
            errors.append(f"Cleanup DELETE {label} failed: {type(exc).__name__}: {exc}")
            return
        if answer.status not in (200, 204, 404):
            errors.append(f"Cleanup DELETE {label} failed: HTTP {answer.status}: {answer.text[:160]}")

    for stray in strays:
        delete(stray.service, stray.path, stray.path)
    if ctx.template_id:
        delete("resource", f"/templates/{enc(ctx.template_id)}", "disposable template")
    if ctx.folder_id:
        delete("resource", f"/folders/{enc(ctx.folder_id)}", "disposable folder")
    if ctx.api_key_id:
        delete("user", f"/users/{enc(ctx.user_uuid)}/api-keys/{enc(ctx.api_key_id)}", "temporary API key")
    return errors


# ---------------------------------------------------------------- CLI


def placeholder_context(host: str, canary_authority: str) -> RunContext:
    """Every identifier the probes need, as placeholders, for --plan."""
    repo = f"https://repo.{host}"
    return RunContext(
        run_id="plan",
        host=host,
        user_uuid="00000000-0000-0000-0000-000000000001",
        user_id="https://metadatacenter.org/users/00000000-0000-0000-0000-000000000001",
        home_folder_id=f"{repo}/folders/00000000-0000-0000-0000-000000000010",
        folder_id=f"{repo}/folders/00000000-0000-0000-0000-000000000100",
        template_id=f"{repo}/templates/00000000-0000-0000-0000-000000000101",
        api_key_id="00000000-0000-0000-0000-000000000102",
        canary_authority=canary_authority,
    )


def parse_categories(value: str) -> list[str]:
    chosen = [item.strip() for item in value.split(",") if item.strip()]
    unknown = sorted(set(chosen) - set(CATEGORIES))
    if unknown or not chosen:
        raise argparse.ArgumentTypeError(f"choose from {', '.join(CATEGORIES)}; got {value!r}")
    return [category for category in CATEGORIES if category in chosen]


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Adversarial HTTP check across CEDAR microservices: SSRF, DoS, URL smuggling and forged tokens."
    )
    parser.add_argument("--cedar-home", type=Path, default=Path(os.environ.get("CEDAR_HOME", Path.home() / "CEDAR")))
    parser.add_argument("--host", default=os.environ.get("CEDAR_HOST", DEFAULT_HOST))
    parser.add_argument("--keycloak-base", default=os.environ.get("CEDAR_KEYCLOAK_BASE", "http://127.0.0.1:8080"))
    parser.add_argument("--keycloak-realm", default=os.environ.get("CEDAR_KEYCLOAK_REALM", "CEDAR"))
    parser.add_argument("--user-login", default=os.environ.get("CEDAR_FRONTEND_local_USER1_LOGIN", "test1@test.com"))
    parser.add_argument("--user-password", default=os.environ.get("CEDAR_FRONTEND_local_USER1_PASSWORD", "test1"))
    parser.add_argument("--http-local", action="store_true", help="Address all services on http://127.0.0.1:<port>.")
    parser.add_argument("--insecure-tls", action="store_true", help="Disable TLS verification for local .orgx certs.")
    parser.add_argument("--output", type=Path, help="Directory to write the JSON report.")
    parser.add_argument("--plan", action="store_true", help="Print the probe inventory with placeholder IDs without running.")
    parser.add_argument(
        "--categories",
        type=parse_categories,
        default=list(CATEGORIES),
        help=f"Comma-separated categories to run. Default: {','.join(CATEGORIES)}.",
    )
    parser.add_argument("--canary-bind", default="127.0.0.1", help="Address the SSRF canary listens on.")
    parser.add_argument(
        "--canary-host",
        help="Host name the probes give for the canary. Default: the bind address. A containerized stack needs "
        "a name that reaches this machine, such as host.docker.internal, with a matching --canary-bind.",
    )
    parser.add_argument(
        "--canary-grace", type=float, default=2.0, help="Seconds to wait for late canary requests after the last probe."
    )
    parser.add_argument(
        "--dos-time-limit", type=float, default=DOS_TIME_LIMIT, help="Seconds within which each dos probe must be answered."
    )
    parser.add_argument(
        "--oversized-bytes",
        type=int,
        default=OVERSIZED_STRING_BYTES,
        help="Length of the oversized JSON string. Default: 24 MiB, above Jackson's 20,000,000-character limit.",
    )
    parser.add_argument(
        "--revocation-wait",
        type=float,
        default=1.0,
        help="Seconds to wait after deleting the temporary API key before replaying against non-user services "
        "(user-server is checked immediately; default 1.0s allows Redis pub/sub invalidation to propagate "
        "while still catching regressions against ApiKeyLookupCache's 10s TTL).",
    )
    return parser.parse_args(argv)


def plan_entry(probe: Probe) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": probe.id,
        "category": probe.category,
        "service": probe.service,
        "method": probe.method,
        "path": probe.path,
        "credential": probe.credential,
        "expectedStatuses": list(probe.expected_statuses),
    }
    if probe.payload:
        entry["payload"] = probe.payload
    if probe.payload_bytes is not None:
        entry["payloadBytes"] = probe.payload_bytes
    if probe.time_limit is not None:
        entry["timeLimitSeconds"] = probe.time_limit
    if probe.control:
        entry["control"] = True
    return entry


def build_plan(args: argparse.Namespace, bases: dict[str, str]) -> dict[str, Any]:
    """The probe inventory, against placeholder identifiers. Touches no service and starts no canary."""
    canary_host = args.canary_host or args.canary_bind
    ctx = placeholder_context(args.host, f"{canary_host}:<port>")
    probes = build_probes(
        ctx,
        args.categories,
        time_limit=args.dos_time_limit,
        oversized_bytes=args.oversized_bytes,
        revocation_wait=args.revocation_wait,
    )
    return {
        "bases": bases,
        "probeCount": len(probes),
        "categories": dict(collections.Counter(p.category for p in probes)),
        "canary": {"bind": args.canary_bind, "host": canary_host, "path": CANARY_PATH, "graceSeconds": args.canary_grace},
        "credentials": {
            label: description
            for label, description in CREDENTIAL_DESCRIPTIONS.items()
            if "auth-token" in args.categories
        },
        "probes": [plan_entry(p) for p in probes],
    }


def setup_failure(result_id: str, service: str, path: str, detail: str) -> ProbeResult:
    """A result for a setup step whose failure weakens or skips probes, so the run cannot pass silently."""
    return ProbeResult(
        id=result_id,
        category=result_id.split(":", 1)[0] if result_id.startswith("auth-token") else "setup",
        service=service,
        method="POST",
        path=path,
        credential="user-jwt",
        expected_statuses=[201],
        actual_status=None,
        elapsed_ms=None,
        outcome="setup_error",
        detail=detail,
    )


def summarize(results: Sequence[ProbeResult]) -> dict[str, int]:
    counts = collections.Counter(r.outcome for r in results)
    return {"total": len(results), **{outcome: counts.get(outcome, 0) for outcome in OUTCOMES}}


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

    redact = Redactor(args.user_password)
    client = RawHttpClient(insecure_tls=args.insecure_tls)
    try:
        jwt, sub = keycloak_token(client, args.keycloak_base, args.keycloak_realm, args.user_login, args.user_password)
    except (RuntimeError, OSError, ValueError, KeyError, ProbeTimeout, http.client.HTTPException) as exc:
        print(redact(f"[setup] Keycloak login failed: {type(exc).__name__}: {exc}"), file=sys.stderr)
        return 2
    redact.add(jwt)

    ctx = RunContext(
        run_id=f"adv-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}",
        host=args.host,
        user_uuid=sub,
    )
    setup_errors: list[str] = []
    cleanup_errors: list[str] = []
    canary = CanaryServer(args.canary_bind, args.canary_host).start()
    ctx.canary_authority = canary.authority
    executor = Executor(client, bases, {}, redact, canary)
    try:
        try:
            profile = fetch_profile(client, bases, jwt, sub)
        except (RuntimeError, ValueError, OSError, ProbeTimeout, http.client.HTTPException) as exc:
            print(redact(f"[setup] {type(exc).__name__}: {exc}"), file=sys.stderr)
            return 2
        ctx.user_id = str(profile.get("@id", ""))
        ctx.home_folder_id = str(profile.get("homeFolderId", ""))
        if "ssrf" in args.categories or "dos" in args.categories:
            try:
                mint_fixtures(client, bases, jwt, ctx)
            except (RuntimeError, ValueError, KeyError, OSError, ProbeTimeout) as exc:
                setup_errors.append(f"{type(exc).__name__}: {exc}")
                executor.results.append(
                    setup_failure(
                        "setup:fixtures",
                        "resource",
                        "/templates",
                        "No disposable template, so the ssrf and dos probes ran against placeholder identifiers",
                    )
                )
        api_key = ""
        public_key: Optional[bytes] = None
        if "auth-token" in args.categories:
            public_key = fetch_realm_public_key(client, args.keycloak_base, args.keycloak_realm)
            if public_key is None:
                setup_errors.append("The realm's public key was unavailable; alg-confusion-hs256 used a random key")
            try:
                api_key = mint_api_key(client, bases, jwt, ctx)
            except (RuntimeError, ValueError, KeyError, OSError, ProbeTimeout) as exc:
                setup_errors.append(f"{type(exc).__name__}: {exc}")
        credentials = build_credentials(jwt, api_key, public_key)
        redact.add(api_key, *(value.split(" ", 1)[1] for value in credentials.values() if " " in value))
        executor.credentials = credentials
        if "auth-token" in args.categories and not api_key:
            executor.results.append(
                setup_failure(
                    "auth-token:user:api-key:mint",
                    "user",
                    f"/users/{enc(ctx.user_uuid)}/api-keys",
                    "No temporary API key, so the API-key controls, scheme confusion and revocation did not run",
                )
            )
        executor.run(
            build_probes(
                ctx,
                args.categories,
                with_api_key=bool(api_key),
                time_limit=args.dos_time_limit,
                oversized_bytes=args.oversized_bytes,
                revocation_wait=args.revocation_wait,
            )
        )
        executor.settle_canary(args.canary_grace)
    finally:
        canary.stop()
        cleanup_errors = cleanup(client, bases, jwt, ctx, executor.strays)

    results = executor.results
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = args.output or (args.cedar_home / ".cedar" / "reports" / "adversarial-http" / stamp)
    report_dir.mkdir(parents=True, exist_ok=True)
    counts = summarize(results)
    by_category: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for r in results:
        by_category[r.category][r.outcome] += 1
    report = {
        "timestamp": stamp,
        "runId": ctx.run_id,
        "bases": bases,
        "categories": list(args.categories),
        "counts": counts,
        "byCategory": {category: dict(outcomes) for category, outcomes in by_category.items()},
        "canary": {"authority": ctx.canary_authority, "hits": [asdict(hit) for hit in canary.hits()]},
        "setupErrors": setup_errors,
        "cleanupErrors": cleanup_errors,
        "failures": [asdict(r) for r in results if r.outcome != "pass"],
        "results": [asdict(r) for r in results],
    }
    report_path = report_dir / "report.json"
    # A final pass over the whole document, so nothing a service echoed can carry a secret into the file.
    report_path.write_text(redact(json.dumps(report, indent=2)) + "\n", encoding="utf-8")

    failing = [outcome for outcome in OUTCOMES if outcome != "pass"]
    print(
        f"Adversarial HTTP check complete: {counts['pass']}/{counts['total']} passed | "
        + " ".join(f"{outcome}={counts[outcome]}" for outcome in failing)
    )
    for r in results:
        if r.outcome != "pass":
            print(
                redact(
                    f"  [{r.outcome.upper()}] {r.id} ({r.service} {r.method} {r.path}) credential={r.credential} "
                    f"status={r.actual_status} expected={r.expected_statuses} :: {r.detail}"
                )
            )
    for heading, errors in (("Setup errors:", setup_errors), ("Cleanup errors:", cleanup_errors)):
        if errors:
            print(heading)
            for error in errors:
                print(redact(f"  - {error}"))
    print(f"Report saved to {report_path}")
    failed = sum(counts[outcome] for outcome in failing)
    return 0 if failed == 0 and not cleanup_errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
