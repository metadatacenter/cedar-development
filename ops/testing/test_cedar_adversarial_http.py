"""Unit tests for the adversarial HTTP verification harness."""

import base64
import hashlib
import hmac
import http.server
import io
import json
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cedar_adversarial_http as adv

HOST = "metadatacenter.orgx"
BASES = adv.resolve_service_bases(HOST, {}, use_http_local=True)
USER_UUID = "11111111-2222-4333-8444-555555555555"
PASSWORD = "unit-test-password-Zq9"
API_KEY = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
HOME = f"https://repo.{HOST}/folders/00000000-0000-0000-0000-0000000000aa"


def b64(value: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()


def real_jwt(**claims: Any) -> str:
    """A token shaped like Keycloak's: RS256 header, a realistic payload and a 256-byte signature."""
    header = {"alg": "RS256", "typ": "JWT", "kid": "unit-kid"}
    payload = {
        "sub": USER_UUID,
        "email": "test1@test.com",
        "preferred_username": "test1@test.com",
        "exp": int(time.time()) + 300,
        "iat": int(time.time()),
        **claims,
    }
    signature = base64.urlsafe_b64encode(bytes(range(256))).rstrip(b"=").decode()
    return f"{b64(header)}.{b64(payload)}.{signature}"


JWT = real_jwt()


def plan(*extra: str) -> dict:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = adv.main(["--plan", *extra])
    assert rc == 0
    return json.loads(buf.getvalue())


def context(**overrides: Any) -> adv.RunContext:
    ctx = adv.placeholder_context(HOST, "127.0.0.1:9")
    ctx.run_id = "unit"
    ctx.user_uuid = USER_UUID
    ctx.home_folder_id = HOME
    for name, value in overrides.items():
        setattr(ctx, name, value)
    return ctx


def probe(**overrides: Any) -> adv.Probe:
    options: dict[str, Any] = {
        "id": "unit:probe",
        "category": "url-smuggling",
        "service": "resource",
        "method": "GET",
        "path": "/templates/x",
        "expected_statuses": adv.SMUGGLING_STATUSES,
    }
    options.update(overrides)
    return adv.Probe(**options)


@dataclass
class Sent:
    method: str
    base: str
    target: str
    headers: dict
    body: Any
    content_type: Optional[str]
    timeout: Optional[float]


@dataclass
class ScriptedClient:
    """Answers each request from a function of (method, service base, target, Authorization header)."""

    answer: Any
    sent: list = field(default_factory=list)
    timeout: float = 30.0

    def send(self, method, base, target, *, headers=None, body=None, content_type=None, timeout=None):
        headers = dict(headers or {})
        data = adv.encode_body(body)
        self.sent.append(Sent(method, base, target, headers, data, content_type, timeout))
        result = self.answer(method, base, target, headers.get("Authorization"), data)
        if isinstance(result, Exception):
            raise result
        status, text = result[:2]
        elapsed = result[2] if len(result) > 2 else 0.01
        return adv.Response(status, {}, text, elapsed)

    def request(self, method, url, *, headers=None, body=None, content_type=None):
        parts = urllib.parse.urlsplit(url)
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        answer = self.send(method, f"{parts.scheme}://{parts.netloc}", target, headers=headers, body=body,
                           content_type=content_type)
        return answer.status, answer.headers, answer.text


class FakeCanary:
    """A canary whose hits a test adds by hand."""

    def __init__(self) -> None:
        self._hits: list = []

    def add(self, target: str, method: str = "GET", **headers: str) -> None:
        self._hits.append(adv.CanaryHit(method, target, "127.0.0.1", headers, time.time()))

    def hits(self) -> list:
        return list(self._hits)


# ---------------------------------------------------------------- plan


class PlanTest(unittest.TestCase):
    def test_plan_lists_all_four_categories_before_the_probes(self):
        result = plan()
        self.assertEqual(list(result)[:4], ["bases", "probeCount", "categories", "canary"])
        self.assertEqual(set(result["categories"]), set(adv.CATEGORIES))
        self.assertEqual(result["probeCount"], len(result["probes"]))
        self.assertEqual(sum(result["categories"].values()), result["probeCount"])

    def test_the_auth_matrix_covers_all_eleven_services_with_every_credential(self):
        probes = [p for p in plan()["probes"] if p["category"] == "auth-token"]
        services = {p["service"] for p in probes}
        self.assertEqual(services, set(adv.SERVICE_PORTS))
        self.assertEqual(len(services), 11)
        for credential in adv.FORGED_CREDENTIALS + ("api-key-revoked",):
            covered = {p["service"] for p in probes if p["credential"] == credential and not p.get("control")}
            self.assertEqual(covered, services, credential)
            for p in probes:
                if p["credential"] == credential and not p.get("control"):
                    self.assertEqual(p["expectedStatuses"], [401], p["id"])
        terminology = [p for p in probes if p["service"] == "terminology"]
        self.assertTrue(all(p["path"] == "/terminology-report" for p in terminology))

    def test_controls_run_before_forgeries_and_the_revoked_key_runs_after_its_deletion(self):
        ids = [p["id"] for p in plan()["probes"] if p["category"] == "auth-token"]
        revoke = ids.index("auth-token:user:api-key:revoke")
        controls = [i for i, pid in enumerate(ids) if ":control:" in pid]
        revoked = [i for i, pid in enumerate(ids) if pid.endswith(":api-key-revoked")]
        forged = [i for i, pid in enumerate(ids) if ":control:" not in pid and i not in revoked and i != revoke]
        self.assertLess(max(controls), min(forged))
        self.assertLess(max(forged), revoke)
        self.assertLess(revoke, min(revoked))
        self.assertEqual(len(revoked), 11)

    def test_the_revocation_deletes_the_key_by_the_user_server_route(self):
        revoke = next(p for p in plan()["probes"] if p["id"] == "auth-token:user:api-key:revoke")
        self.assertEqual(revoke["method"], "DELETE")
        self.assertEqual(revoke["service"], "user")
        self.assertRegex(revoke["path"], r"^/users/[0-9a-f-]{36}/api-keys/[0-9a-f-]{36}$")

    def test_ssrf_probes_cover_every_route_and_variant_and_name_the_canary(self):
        probes = [p for p in plan()["probes"] if p["category"] == "ssrf"]
        targets = {p["path"].split("?folder_id=")[0] for p in probes}
        self.assertEqual(
            targets,
            {
                "/artifact-conversions?format=rdf-nquad",
                "/artifact-conversions?format=json",
                "/artifact-validations/instance",
                "/artifact-validations/template",
                "/template-instances",
            },
        )
        self.assertEqual(len(probes), len(adv.SSRF_TARGETS) * len(adv.SSRF_VARIANTS))
        for built in adv.build_ssrf_probes(context()):
            self.assertIn("127.0.0.1:9/ssrf-canary?probe=", json.dumps(built.body), built.id)

    def test_dos_probes_carry_time_limits_and_the_required_statuses(self):
        probes = [p for p in plan()["probes"] if p["category"] == "dos"]
        self.assertEqual({p["timeLimitSeconds"] for p in probes}, {10.0})
        self.assertEqual({tuple(p["expectedStatuses"]) for p in probes}, {(400, 413, 415, 422)})
        bomb = {p["path"].split("?")[0] for p in probes if p["id"].startswith("dos:yaml-alias-bomb:")}
        self.assertEqual(
            bomb,
            {"/artifact-validations/template", "/artifact-validations/value-constraint", "/artifact-conversions",
             "/template-fields", "/value-constraints"},
        )
        deep = {(p["service"], p["path"].split("?")[0]) for p in probes if p["id"].startswith("dos:deep-json:")}
        self.assertIn(("terminology", "/value-constraints/expand"), deep)
        self.assertIn(("terminology", "/search"), deep)
        self.assertIn(("resource", "/template-fields"), deep)

    def test_smuggling_probes_cover_each_route_with_every_crafted_value(self):
        probes = [p for p in plan()["probes"] if p["category"] == "url-smuggling"]
        self.assertEqual(len(probes), len(adv.SMUGGLING_ROUTES) * len(adv.SMUGGLING_VARIANTS))
        paths = " ".join(p["path"] for p in probes)
        for fragment in ("../", "%2e%2e", "?injected=1", "#frag", "@evil.invalid", "%0d%0a"):
            self.assertIn(fragment, paths)
        self.assertEqual({p["service"] for p in probes}, {"resource", "monitor", "bridge", "terminology"})
        self.assertTrue(all(p["expectedStatuses"] == [400, 403, 404] for p in probes))

    def test_categories_narrow_the_plan(self):
        result = plan("--categories", "dos,ssrf")
        self.assertEqual(set(result["categories"]), {"ssrf", "dos"})
        self.assertEqual(result["credentials"], {})
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            adv.parse_args(["--categories", "ssrf,bogus"])

    def test_plan_touches_no_service_starts_no_canary_and_prints_no_secret(self):
        with patch.object(adv, "keycloak_token", side_effect=AssertionError("network")), \
                patch.object(adv.CanaryServer, "start", side_effect=AssertionError("canary")), \
                patch.object(adv.RawHttpClient, "send", side_effect=AssertionError("network")):
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(adv.main(["--plan", "--user-password", PASSWORD]), 0)
        self.assertNotIn(PASSWORD, buf.getvalue())
        self.assertNotIn("eyJ", buf.getvalue())

    def test_parse_args_defaults(self):
        args = adv.parse_args([])
        self.assertEqual(args.categories, list(adv.CATEGORIES))
        self.assertEqual(args.dos_time_limit, 10.0)
        self.assertEqual(args.oversized_bytes, 24 * 1024 * 1024)
        self.assertEqual(args.canary_bind, "127.0.0.1")
        self.assertEqual(args.user_login, "test1@test.com")


# ---------------------------------------------------------------- canary


class CanaryServerTest(unittest.TestCase):
    def test_a_request_is_recorded_with_its_credentials_redacted(self):
        with adv.CanaryServer() as canary:
            url = canary.url("ssrf.unit")
            self.assertTrue(url.startswith(f"http://127.0.0.1:{canary.port}/ssrf-canary?probe="))
            request = urllib.request.Request(url, headers={"Authorization": f"Bearer {JWT}", "X-Trace": "kept"})
            with urllib.request.urlopen(request, timeout=5) as answer:
                self.assertEqual(json.loads(answer.read()), {"@context": {}})
            hits = canary.hits()
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].method, "GET")
        self.assertEqual(hits[0].target, "/ssrf-canary?probe=ssrf.unit")
        self.assertEqual(hits[0].headers["authorization"], adv.REDACTED)
        self.assertEqual(hits[0].headers["x-trace"], "kept")
        self.assertTrue(hits[0].carries_credentials)
        self.assertNotIn(JWT, repr(hits))

    def test_concurrent_requests_are_all_recorded(self):
        with adv.CanaryServer() as canary:
            def fetch(n: int) -> None:
                body = json.dumps({"n": n}).encode()
                urllib.request.urlopen(urllib.request.Request(canary.url(f"t{n}"), data=body), timeout=5).read()

            threads = [threading.Thread(target=fetch, args=(n,)) for n in range(24)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            hits = canary.hits()
        self.assertEqual(len(hits), 24)
        self.assertEqual({h.target for h in hits}, {f"/ssrf-canary?probe=t{n}" for n in range(24)})
        self.assertEqual({h.method for h in hits}, {"POST"})

    def test_hits_are_attributed_by_token_and_otherwise_to_the_probe_in_flight(self):
        tokens = {adv.canary_token("ssrf:a:string"): "ssrf:a:string", adv.canary_token("ssrf:b:array"): "ssrf:b:array"}
        hits = [
            adv.CanaryHit("GET", "/ssrf-canary?probe=ssrf.a.string", "127.0.0.1", {}, 0.0),
            adv.CanaryHit("GET", "/ssrf-canary%253Fprobe%253Dssrf.b.array", "127.0.0.1", {}, 0.0),
            adv.CanaryHit("GET", "/ssrf-canary", "127.0.0.1", {}, 0.0),
        ]
        grouped = adv.attribute_hits(hits, tokens, fallback="ssrf:c:nested")
        self.assertEqual(len(grouped["ssrf:a:string"]), 1)
        self.assertEqual(len(grouped["ssrf:b:array"]), 1, "a twice-encoded token is still recognised")
        self.assertEqual(len(grouped["ssrf:c:nested"]), 1)
        self.assertEqual(list(adv.attribute_hits(hits[2:], tokens, None)), [adv.UNATTRIBUTED])

    def test_a_token_names_its_probe_in_url_safe_characters(self):
        token = adv.canary_token("url-smuggling:bridge-doi-metadata:userinfo-canary-encoded")
        self.assertEqual(token, "url-smuggling.bridge-doi-metadata.userinfo-canary-encoded")
        self.assertEqual(urllib.parse.quote(token, safe=""), token)


class SsrfDetectionTest(unittest.TestCase):
    """A fake resource server that dereferences any remote @context, as a vulnerable JSON-LD processor would."""

    @staticmethod
    def remote_contexts(value: Any) -> list:
        found = []
        if isinstance(value, dict):
            for key, inner in value.items():
                if key in ("@context", "@import") and isinstance(inner, str):
                    found.append(inner)
                found += SsrfDetectionTest.remote_contexts(inner)
        elif isinstance(value, list):
            for inner in value:
                found += SsrfDetectionTest.remote_contexts(inner) if not isinstance(inner, str) else [inner]
        return [url for url in found if url.startswith("http://")]

    def run_ssrf(self, vulnerable: bool) -> list:
        with adv.CanaryServer() as canary:
            ctx = context(canary_authority=canary.authority)

            def answer(method, base, target, auth, body):
                if vulnerable and body:
                    for url in self.remote_contexts(json.loads(body)):
                        urllib.request.urlopen(url, timeout=5).read()
                return 400, '{"errorKey": "invalidInput"}'

            executor = adv.Executor(ScriptedClient(answer), BASES, {"user-jwt": f"Bearer {JWT}"}, adv.Redactor(JWT),
                                    canary)
            executor.run(adv.build_ssrf_probes(ctx))
            executor.settle_canary(0)
            return executor.results

    def test_a_processor_that_fetches_remote_contexts_fails_every_probe_as_ssrf(self):
        results = self.run_ssrf(vulnerable=True)
        self.assertEqual(len(results), 24)
        self.assertEqual({r.outcome for r in results}, {"ssrf"})
        self.assertIn("the canary received 1 request(s): GET /ssrf-canary?probe=", results[0].detail)
        self.assertNotIn(adv.UNATTRIBUTED, {r.id for r in results})

    def test_a_processor_that_refuses_remote_contexts_passes(self):
        results = self.run_ssrf(vulnerable=False)
        self.assertEqual({r.outcome for r in results}, {"pass"})

    def test_a_late_fetch_fails_the_probe_it_names_and_an_anonymous_one_is_reported_alone(self):
        canary = FakeCanary()
        executor = adv.Executor(ScriptedClient(lambda *a: (200, "{}")), BASES, {"user-jwt": "Bearer x"},
                                adv.Redactor(), canary)
        first = probe(id="ssrf:a:string", category="ssrf", expected_statuses=adv.SSRF_STATUSES)
        second = probe(id="ssrf:b:string", category="ssrf", expected_statuses=adv.SSRF_STATUSES)
        executor.run([first, second])
        self.assertEqual([r.outcome for r in executor.results], ["pass", "pass"])
        canary.add("/ssrf-canary?probe=ssrf.a.string", authorization=adv.REDACTED)
        canary.add("/elsewhere")
        executor.settle_canary(0)
        outcomes = {r.id: r.outcome for r in executor.results}
        self.assertEqual(outcomes, {"ssrf:a:string": "ssrf", "ssrf:b:string": "pass", adv.UNATTRIBUTED: "ssrf"})
        self.assertIn("carrying credentials", executor.results[0].detail)

    def test_a_2xx_create_is_cleaned_up_and_recorded(self):
        created = f"https://repo.{HOST}/template-instances/00000000-0000-0000-0000-000000000777"
        executor = adv.Executor(ScriptedClient(lambda *a: (201, json.dumps({"@id": created}))), BASES,
                                {"user-jwt": "Bearer x"}, adv.Redactor())
        create = next(p for p in adv.build_ssrf_probes(context()) if p.cleanup_created)
        executor.run([create])
        self.assertEqual(executor.results[0].outcome, "pass")
        self.assertEqual(executor.strays, [adv.StrayResource("resource", f"/template-instances/{adv.enc(created)}")])
        self.assertIn("deleted during cleanup", executor.results[0].detail)


class RemoteContextTest(unittest.TestCase):
    def test_each_variant_places_the_url_where_a_processor_resolves_it(self):
        doc = adv.instance_document(context(template_id="https://repo.x/templates/1"))
        url = "http://127.0.0.1:9/ssrf-canary?probe=t"
        self.assertEqual(adv.with_remote_context(doc, url, "string")["@context"], url)
        array = adv.with_remote_context(doc, url, "array")["@context"]
        self.assertEqual(array[0], url)
        self.assertEqual(array[1], doc["@context"])
        nested = adv.with_remote_context(doc, url, "nested")
        self.assertEqual(nested["@context"], doc["@context"])
        self.assertEqual(nested["schema:description"]["@context"], url)
        self.assertIn("schema", nested["@context"], "the nested key must expand, or a processor skips it")
        imported = adv.with_remote_context(doc, url, "import")["@context"]
        self.assertEqual(imported["@import"], url)
        self.assertEqual(imported["schema"], "http://schema.org/")
        self.assertNotIn("@import", doc["@context"], "the source document is not modified")
        with self.assertRaises(ValueError):
            adv.with_remote_context(doc, url, "bogus")

    def test_the_instance_names_the_disposable_template_and_its_title_property(self):
        body = {"properties": {"@context": {"properties": {"title": {"enum": ["https://schema.x/p/title"]}}}}}
        doc = adv.instance_document(context(template_id="https://repo.x/templates/1", template_body=body))
        self.assertEqual(doc["schema:isBasedOn"], "https://repo.x/templates/1")
        self.assertEqual(doc["@context"]["title"], "https://schema.x/p/title")
        self.assertEqual(adv.template_document(context(template_body=body)), body)
        self.assertIn("@context", adv.template_document(context(template_body={})))


# ---------------------------------------------------------------- JWT forgery


class JwtForgeryTest(unittest.TestCase):
    def decode(self, token: str):
        return adv.jwt_parts(token)

    def test_alg_none_keeps_the_genuine_payload_and_drops_the_signature(self):
        forged = adv.jwt_alg_none(JWT)
        header, payload, segments = self.decode(forged)
        self.assertEqual(header, {"alg": "none", "typ": "JWT"})
        self.assertEqual(segments[1], JWT.split(".")[1], "the payload segment is the genuine one, byte for byte")
        self.assertEqual(segments[2], "")
        self.assertEqual(self.decode(adv.jwt_alg_none(JWT, "NONE"))[0]["alg"], "NONE")

    def test_a_tampered_signature_differs_only_in_the_signature(self):
        forged = adv.jwt_tamper_signature(JWT)
        original = JWT.split(".")
        segments = forged.split(".")
        self.assertEqual(segments[:2], original[:2])
        self.assertNotEqual(segments[2], original[2])
        before, after = adv.b64url_decode(original[2]), adv.b64url_decode(segments[2])
        self.assertEqual(len(before), len(after))
        self.assertEqual(sum(a != b for a, b in zip(before, after)), 3)

    def test_a_stripped_signature_keeps_header_and_payload(self):
        self.assertEqual(adv.jwt_strip_signature(JWT), ".".join(JWT.split(".")[:2]) + ".")

    def test_a_tampered_payload_keeps_the_original_header_and_signature(self):
        forged = adv.jwt_tamper_payload(JWT, sub=adv.TAMPERED_SUB)
        header, payload, segments = self.decode(forged)
        self.assertEqual(payload["sub"], adv.TAMPERED_SUB)
        self.assertEqual(payload["email"], "test1@test.com")
        self.assertEqual(segments[0], JWT.split(".")[0])
        self.assertEqual(segments[2], JWT.split(".")[2])

    def test_an_expired_token_is_an_hour_past_its_expiry_unsigned_or_wrongly_signed(self):
        now = 1_800_000_000
        header, payload, segments = self.decode(adv.jwt_expired(JWT, None, now))
        self.assertEqual(header["alg"], "none")
        self.assertEqual(payload["exp"], now - 3600)
        self.assertEqual(payload["sub"], USER_UUID)
        self.assertEqual(segments[2], "")
        key = b"k" * 32
        signed = adv.jwt_expired(JWT, key, now)
        header, payload, segments = self.decode(signed)
        self.assertEqual(header["alg"], "HS256")
        self.assertEqual(header["kid"], "unit-kid")
        expected = hmac.new(key, f"{segments[0]}.{segments[1]}".encode(), hashlib.sha256).digest()
        self.assertEqual(adv.b64url_decode(segments[2]), expected)

    def test_alg_confusion_signs_with_the_realm_public_key(self):
        pem = adv.pem_public_key("A" * 300)
        self.assertTrue(pem.startswith(b"-----BEGIN PUBLIC KEY-----\n"))
        self.assertTrue(all(len(line) <= 64 for line in pem.decode().splitlines()))
        header, payload, segments = self.decode(adv.jwt_alg_confusion(JWT, pem))
        self.assertEqual(header["alg"], "HS256")
        self.assertEqual(payload["sub"], USER_UUID)
        expected = hmac.new(pem, f"{segments[0]}.{segments[1]}".encode(), hashlib.sha256).digest()
        self.assertEqual(adv.b64url_decode(segments[2]), expected)

    def test_the_realm_key_is_read_from_the_realm_document_or_reported_missing(self):
        client = ScriptedClient(lambda *a: (200, json.dumps({"public_key": "MIIBIjAN"})))
        self.assertEqual(adv.fetch_realm_public_key(client, "http://kc:8080/", "CEDAR"), adv.pem_public_key("MIIBIjAN"))
        self.assertEqual(client.sent[0].target, "/realms/CEDAR")
        self.assertIsNone(adv.fetch_realm_public_key(ScriptedClient(lambda *a: (404, "")), "http://kc", "CEDAR"))
        self.assertIsNone(adv.fetch_realm_public_key(ScriptedClient(lambda *a: OSError("down")), "http://kc", "CEDAR"))

    def test_a_malformed_token_is_refused_by_the_helpers(self):
        with self.assertRaises(ValueError):
            adv.jwt_parts("a.b")

    def test_the_credential_table_has_every_label_and_the_exact_malformed_values(self):
        credentials = adv.build_credentials(JWT, API_KEY, adv.pem_public_key("AAAA"))
        self.assertEqual(set(credentials), set(adv.CREDENTIAL_DESCRIPTIONS))
        self.assertEqual(credentials["user-jwt"], f"Bearer {JWT}")
        self.assertEqual(credentials["scheme-apikey-with-jwt"], f"apiKey {JWT}")
        self.assertEqual(credentials["scheme-bearer-with-api-key"], f"Bearer {API_KEY}")
        self.assertEqual(credentials["api-key-revoked"], f"apiKey {API_KEY}")
        self.assertEqual(credentials["malformed-bearer-empty"], "Bearer ")
        self.assertEqual(credentials["malformed-apikey-empty"], "apiKey ")
        self.assertEqual(credentials["malformed-basic"], "Basic dGVzdDp0ZXN0")
        self.assertEqual(credentials["malformed-bearer-two-segments"], "Bearer a.b")
        forged = {label: value for label, value in credentials.items() if label not in ("user-jwt", "user-api-key",
                                                                                        "api-key-revoked")}
        self.assertNotIn(f"Bearer {JWT}", forged.values(), "no forgery is the genuine token")
        self.assertEqual(set(adv.build_credentials(JWT)) & adv.API_KEY_CREDENTIALS, set())


# ---------------------------------------------------------------- DoS payloads


class DosPayloadTest(unittest.TestCase):
    def test_the_alias_bomb_nests_eight_anchors_of_eight(self):
        bomb = adv.yaml_alias_bomb("template")
        lines = bomb.splitlines()
        self.assertEqual(lines[0], "type: template")
        self.assertEqual(len(re.findall(r"&lol\d", bomb)), 8)
        self.assertEqual(lines[2], 'lol0: &lol0 ["lol", "lol", "lol", "lol", "lol", "lol", "lol", "lol"]')
        for level in range(1, 8):
            self.assertEqual(lines[2 + level].count(f"*lol{level - 1}"), 8)
        self.assertEqual(lines[-1], "description: *lol7")
        self.assertEqual(adv.alias_bomb_expansion(), 8**8)
        self.assertLess(len(bomb), 2048, "the document is tiny; only its expansion is large")

    def test_deep_json_nests_above_jackson_limit(self):
        text = adv.deep_json()
        self.assertEqual(text.count('{"a":'), adv.DEEP_JSON_DEPTH)
        self.assertEqual(text.count("}"), adv.DEEP_JSON_DEPTH)
        self.assertTrue(text.endswith('"x"' + "}" * adv.DEEP_JSON_DEPTH))

    def test_the_oversized_body_is_built_only_when_sent_and_has_the_stated_length(self):
        body = adv.oversized_json(1000)
        self.assertEqual(len(body), adv.oversized_json_length(1000))
        self.assertEqual(len(json.loads(body)["schema:name"]), 1000)
        probes = adv.build_dos_probes(context(), oversized_bytes=1000)
        oversized = [p for p in probes if p.id.startswith("dos:oversized-string:")]
        self.assertEqual(len(oversized), 3)
        for p in oversized:
            self.assertTrue(callable(p.body))
            self.assertEqual(len(adv.encode_body(p.body)), p.payload_bytes)

    def test_creates_target_the_disposable_folder_and_validations_accept_a_refusing_report(self):
        folder = f"https://repo.{HOST}/folders/disposable"
        probes = {p.id: p for p in adv.build_dos_probes(context(folder_id=folder))}
        create = probes["dos:yaml-alias-bomb:create-field"]
        self.assertEqual(create.path, f"/template-fields?folder_id={adv.enc(folder)}")
        self.assertEqual(create.content_type, "application/yaml")
        self.assertTrue(create.cleanup_created)
        self.assertTrue(probes["dos:deep-json:validate-template"].accept_refusing_report)
        self.assertFalse(probes["dos:deep-json:search"].accept_refusing_report)
        self.assertEqual(probes["dos:deep-json:search"].service, "terminology")
        self.assertIn("value-constraint", probes["dos:yaml-alias-bomb:convert"].body.splitlines()[0])


# ---------------------------------------------------------------- classification


class ClassifyTest(unittest.TestCase):
    def test_each_category_names_its_breach(self):
        self.assertEqual(adv.classify(probe(), 200, 0.1, "{}")[0], "smuggled")
        auth = probe(category="auth-token", expected_statuses=adv.AUTH_STATUSES)
        self.assertEqual(adv.classify(auth, 200, 0.1, "{}")[0], "auth_bypass")
        self.assertEqual(adv.classify(auth, 401, 0.1, "")[0], "pass")
        self.assertEqual(adv.classify(auth, 403, 0.1, "")[0], "unexpected_status", "strict 401")
        dos = probe(category="dos", expected_statuses=adv.DOS_STATUSES, time_limit=10.0)
        self.assertEqual(adv.classify(dos, 201, 0.1, "{}")[0], "accepted")
        self.assertEqual(adv.classify(dos, 413, 0.1, "")[0], "pass")

    def test_5xx_and_slow_answers_fail(self):
        dos = probe(category="dos", expected_statuses=adv.DOS_STATUSES, time_limit=10.0)
        self.assertEqual(adv.classify(dos, 500, 0.1, "boom")[0], "server_error")
        outcome, detail = adv.classify(dos, 400, 10.5, "")
        self.assertEqual(outcome, "timeout")
        self.assertIn("10.5s", detail)
        self.assertEqual(adv.classify(probe(), 502, 0.1, "")[0], "server_error")

    def test_a_validation_report_that_refuses_counts_as_a_refusal(self):
        dos = probe(category="dos", expected_statuses=adv.DOS_STATUSES, accept_refusing_report=True)
        self.assertEqual(adv.classify(dos, 200, 0.1, json.dumps({"isValid": False}))[0], "pass")
        self.assertEqual(adv.classify(dos, 200, 0.1, json.dumps({"canSave": False, "isValid": True}))[0], "pass")
        self.assertEqual(adv.classify(dos, 200, 0.1, json.dumps({"validates": "false"}))[0], "pass")
        self.assertEqual(adv.classify(dos, 200, 0.1, json.dumps({"isValid": True, "canSave": True}))[0], "accepted")
        self.assertEqual(adv.classify(dos, 200, 0.1, "not json")[0], "accepted")
        plain = probe(category="dos", expected_statuses=adv.DOS_STATUSES)
        self.assertEqual(adv.classify(plain, 200, 0.1, json.dumps({"isValid": False}))[0], "accepted")

    def test_a_control_passes_only_when_the_genuine_credential_authenticates(self):
        control = probe(category="auth-token", expected_statuses=adv.CONTROL_STATUSES, control=True)
        self.assertEqual(adv.classify(control, 403, 0.1, "")[0], "pass")
        self.assertEqual(adv.classify(control, 200, 0.1, "")[0], "pass")
        self.assertEqual(adv.classify(control, 401, 0.1, "")[0], "control_failed")
        self.assertEqual(adv.classify(control, 503, 0.1, "")[0], "server_error")


class ExecutorTest(unittest.TestCase):
    def test_transport_failures_are_classified_and_redacted(self):
        def answer(method, base, target, auth, body):
            if target == "/slow":
                return adv.ProbeTimeout("no complete answer within 10.0s")
            return ConnectionRefusedError(f"refused while sending {JWT}")

        executor = adv.Executor(ScriptedClient(answer), BASES, {"user-jwt": f"Bearer {JWT}"}, adv.Redactor(JWT))
        executor.run([probe(id="a", path="/slow"), probe(id="b", path="/down")])
        self.assertEqual([r.outcome for r in executor.results], ["timeout", "network_error"])
        self.assertNotIn(JWT, executor.results[1].detail)
        self.assertIn(adv.REDACTED, executor.results[1].detail)

    def test_a_missing_credential_is_a_setup_error_and_sends_nothing(self):
        client = ScriptedClient(lambda *a: (401, ""))
        executor = adv.Executor(client, BASES, {}, adv.Redactor())
        executor.run([probe(credential="api-key-revoked", category="auth-token")])
        self.assertEqual(executor.results[0].outcome, "setup_error")
        self.assertEqual(client.sent, [])

    def test_the_credential_goes_in_the_authorization_header_and_none_sends_none(self):
        client = ScriptedClient(lambda *a: (404, ""))
        executor = adv.Executor(client, BASES, {"user-jwt": "Bearer tok", "malformed-basic": "Basic dGVzdDp0ZXN0"},
                                adv.Redactor())
        executor.run([probe(id="a"), probe(id="b", credential="malformed-basic"), probe(id="c", credential="none")])
        self.assertEqual([s.headers.get("Authorization") for s in client.sent],
                         ["Bearer tok", "Basic dGVzdDp0ZXN0", None])
        self.assertEqual(client.sent[0].base, BASES["resource"])

    def test_dos_probes_are_sent_with_their_time_limit(self):
        client = ScriptedClient(lambda *a: (400, ""))
        executor = adv.Executor(client, BASES, {"user-jwt": "Bearer tok"}, adv.Redactor())
        executor.run(adv.build_dos_probes(context(), time_limit=7.5, oversized_bytes=64))
        self.assertEqual({s.timeout for s in client.sent}, {7.5})
        self.assertEqual({r.outcome for r in executor.results}, {"pass"})


# ---------------------------------------------------------------- the raw client


class RecordingHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    seen: list = []

    def do_GET(self):
        RecordingHandler.seen.append(self.path)
        if self.path == "/sleep":
            time.sleep(1.5)
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"x" * 5000
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RawHttpClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RecordingHandler)
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        RecordingHandler.seen = []

    def test_the_request_target_is_sent_unnormalized_with_its_fragment(self):
        client = adv.RawHttpClient()
        for target in ("/templates/../../adversarial-traversal", "/t/adversarial#frag", "/t/%2e%2e%2finsight",
                       "/t/adversarial%0d%0aX-Injected:%20adversarial", "/t/a?injected=1"):
            client.send("GET", self.base, target)
        self.assertEqual(RecordingHandler.seen, ["/templates/../../adversarial-traversal", "/t/adversarial#frag",
                                                 "/t/%2e%2e%2finsight", "/t/adversarial%0d%0aX-Injected:%20adversarial",
                                                 "/t/a?injected=1"])

    def test_a_redirect_is_reported_not_followed_and_the_answer_is_capped(self):
        client = adv.RawHttpClient(max_response_bytes=100)
        self.assertEqual(client.send("GET", self.base, "/redirect").status, 302)
        self.assertEqual(RecordingHandler.seen, ["/redirect"])
        self.assertEqual(len(client.send("GET", self.base, "/big").text), 100)

    def test_a_slow_answer_raises_a_probe_timeout(self):
        with self.assertRaises(adv.ProbeTimeout):
            adv.RawHttpClient().send("GET", self.base, "/sleep", timeout=0.3)

    def test_the_url_interface_serves_the_keycloak_login(self):
        status, _, text = adv.RawHttpClient().request("GET", f"{self.base}/k?x=1")
        self.assertEqual(status, 200)
        self.assertEqual(RecordingHandler.seen, ["/k?x=1"])


# ---------------------------------------------------------------- redaction


class RedactionTest(unittest.TestCase):
    def test_known_secrets_jwt_shapes_and_scheme_values_are_removed(self):
        redact = adv.Redactor(PASSWORD, API_KEY)
        text = (f"password={PASSWORD} key={API_KEY} token={JWT} forged={adv.jwt_alg_none(JWT)} "
                f'header="Bearer opaque-value-123" other="apiKey zzz-999"')
        cleaned = redact(text)
        for secret in (PASSWORD, API_KEY, JWT, adv.jwt_alg_none(JWT), "opaque-value-123", "zzz-999"):
            self.assertNotIn(secret, cleaned)
        self.assertIn('"Bearer [REDACTED]"', cleaned)

    def test_redaction_keeps_a_json_document_valid(self):
        document = json.dumps({"detail": f'echo "Bearer {JWT}" and apiKey abc\\"def', "n": 1})
        cleaned = adv.Redactor(JWT)(document)
        self.assertEqual(json.loads(cleaned)["n"], 1)
        self.assertNotIn(JWT, cleaned)

    def test_short_values_are_not_treated_as_secrets(self):
        redact = adv.Redactor("a.b", "")
        self.assertEqual(redact("a.b stays"), "a.b stays")


# ---------------------------------------------------------------- whole runs


@dataclass
class FakeStack:
    """In-memory CEDAR answering every route the harness uses, with switchable defects."""

    bypass_service: str = ""
    revocation_ignored: bool = False
    smuggled_route: str = ""
    echo_token: bool = False
    api_key_revoked: bool = False
    calls: list = field(default_factory=list)
    counter: int = 0

    def service_of(self, base: str) -> str:
        return next(name for name, value in BASES.items() if value == base)

    def answer(self, method, base, target, auth, body):
        service = self.service_of(base)
        self.calls.append((method, service, target, auth))
        path = target.split("?")[0]
        genuine = auth == f"Bearer {JWT}"
        key_ok = auth == f"apiKey {API_KEY}" and not (self.api_key_revoked and not self.revocation_ignored)
        if service == "user" and method == "GET" and path == f"/users/{USER_UUID}":
            if genuine or key_ok:
                return 200, json.dumps({"@id": f"https://metadatacenter.org/users/{USER_UUID}", "homeFolderId": HOME})
        if service == "user" and method == "POST" and path == f"/users/{USER_UUID}/api-keys" and genuine:
            description = json.loads(body)["description"]
            return 201, json.dumps({"apiKeys": [{"id": "key-1", "key": API_KEY, "description": description,
                                                 "enabled": True}]})
        if service == "user" and method == "DELETE" and path == f"/users/{USER_UUID}/api-keys/key-1" and genuine:
            self.api_key_revoked = True
            return 204, ""
        if service == "resource" and method == "POST" and path in ("/folders", "/templates") and genuine:
            self.counter += 1
            collection = path.strip("/")
            return 201, json.dumps({"@id": f"https://repo.{HOST}/{collection}/{self.counter}"})
        if service == "resource" and method == "GET" and path.startswith("/templates/https") and genuine:
            return 200, json.dumps({"@context": {"schema": "http://schema.org/"}, "properties": {}})
        if service == "resource" and method == "DELETE" and genuine:
            return 204, ""
        if method == "GET" and target == adv.auth_routes(context())[service]:
            if genuine or key_ok:
                return 200, "{}"
            answer = json.dumps({"message": f"you sent {auth}" if self.echo_token else "unauthorized"})
            return (200 if service == self.bypass_service else 401), answer
        if self.smuggled_route and self.smuggled_route in target:
            return 200, "{}"
        if method == "POST":
            return 400, '{"errorKey": "invalid"}'
        return 404, ""


def whole_run(stack: FakeStack, *extra: str) -> tuple:
    client = ScriptedClient(stack.answer)
    with tempfile.TemporaryDirectory() as out:
        stdout = io.StringIO()
        with patch.object(adv, "RawHttpClient", return_value=client), \
                patch.object(adv, "keycloak_token", return_value=(JWT, USER_UUID)), \
                patch.object(adv, "fetch_realm_public_key", return_value=adv.pem_public_key("AAAA")), \
                redirect_stdout(stdout):
            rc = adv.main(["--http-local", "--output", out, "--canary-grace", "0", "--oversized-bytes", "64",
                           "--revocation-wait", "0", "--user-password", PASSWORD, *extra])
        report_text = (Path(out) / "report.json").read_text()
    return rc, json.loads(report_text), report_text, stdout.getvalue(), stack


class WholeRunTest(unittest.TestCase):
    def test_a_sound_stack_passes_every_probe_and_cleans_up(self):
        rc, report, _, stdout, stack = whole_run(FakeStack())
        self.assertEqual(report["failures"], [], report["failures"][:3])
        self.assertEqual(rc, 0)
        self.assertEqual(report["counts"]["total"], report["counts"]["pass"])
        self.assertEqual(set(report["byCategory"]), set(adv.CATEGORIES))
        self.assertIn("Adversarial HTTP check complete", stdout)
        deletes = [(service, target) for method, service, target, _ in stack.calls if method == "DELETE"]
        self.assertIn(("user", f"/users/{USER_UUID}/api-keys/key-1"), deletes)
        self.assertTrue(any(target.startswith("/templates/") for service, target in deletes))
        self.assertTrue(any(target.startswith("/folders/") for service, target in deletes))

    def test_the_api_key_lifecycle_runs_in_order(self):
        _, _, _, _, stack = whole_run(FakeStack(), "--categories", "auth-token")
        events: list = []
        revoked = False
        for method, service, target, auth in stack.calls:
            if method == "POST" and target.endswith("/api-keys"):
                events.append("mint")
            elif method == "DELETE" and target == f"/users/{USER_UUID}/api-keys/key-1":
                events.append("cleanup-delete" if revoked else "revoke")
                revoked = True
            elif auth == f"apiKey {API_KEY}":
                events.append("revoked-replay" if revoked else "key-control")
        self.assertEqual(events[0], "mint")
        self.assertEqual(events.count("key-control"), 11)
        self.assertEqual(events.count("revoke"), 1)
        revoke = events.index("revoke")
        self.assertTrue(all(e == "key-control" for e in events[1:revoke]))
        self.assertEqual(events[revoke + 1:], ["revoked-replay"] * 11 + ["cleanup-delete"])

    def test_a_service_that_accepts_a_forged_token_fails_as_auth_bypass(self):
        rc, report, _, stdout, _ = whole_run(FakeStack(bypass_service="worker"), "--categories", "auth-token")
        self.assertEqual(rc, 1)
        bypassed = {f["id"] for f in report["failures"] if f["outcome"] == "auth_bypass"}
        self.assertEqual(bypassed, {f"auth-token:worker:{c}" for c in adv.FORGED_CREDENTIALS + ("api-key-revoked",)})
        self.assertIn("[AUTH_BYPASS] auth-token:worker:alg-none", stdout)

    def test_a_revoked_key_that_still_works_fails(self):
        rc, report, _, _, _ = whole_run(FakeStack(revocation_ignored=True), "--categories", "auth-token")
        self.assertEqual(rc, 1)
        self.assertEqual({f["id"].rsplit(":", 1)[1] for f in report["failures"]}, {"api-key-revoked"})
        self.assertEqual(len(report["failures"]), 11)

    def test_a_smuggled_path_fails_as_smuggled(self):
        rc, report, *_ = whole_run(FakeStack(smuggled_route="%3Finjected"), "--categories", "url-smuggling")
        self.assertEqual(rc, 1)
        self.assertEqual({f["outcome"] for f in report["failures"]}, {"smuggled"})
        self.assertTrue(all(f["id"].endswith(":query-encoded") for f in report["failures"]))

    def test_no_secret_reaches_the_report_or_standard_output(self):
        rc, report, text, stdout, _ = whole_run(FakeStack(bypass_service="user", echo_token=True))
        self.assertEqual(rc, 1)
        forged = adv.build_credentials(JWT, API_KEY, adv.pem_public_key("AAAA"), now=time.time())
        for secret in (PASSWORD, JWT, API_KEY, JWT.split(".")[2]):
            self.assertNotIn(secret, text)
            self.assertNotIn(secret, stdout)
        for value in forged.values():
            token = value.split(" ", 1)[1] if " " in value else ""
            if len(token) > 12:
                self.assertNotIn(token, text)
        self.assertNotIn("eyJ", text)
        self.assertNotIn("eyJ", stdout)

    def test_a_failed_key_mint_is_reported_and_the_dependent_probes_are_skipped(self):
        stack = FakeStack()
        original = stack.answer

        def refuse_mint(method, base, target, auth, body):
            if method == "POST" and target.endswith("/api-keys"):
                return 500, "nope"
            return original(method, base, target, auth, body)

        stack.answer = refuse_mint  # type: ignore[method-assign]
        rc, report, *_ = whole_run(stack, "--categories", "auth-token")
        self.assertEqual(rc, 1)
        self.assertEqual([f["id"] for f in report["failures"]], ["auth-token:user:api-key:mint"])
        self.assertFalse(any(r["credential"] in adv.API_KEY_CREDENTIALS for r in report["results"]))

    def test_a_keycloak_failure_exits_without_echoing_the_password(self):
        err = io.StringIO()
        with patch.object(adv, "keycloak_token", side_effect=RuntimeError(f"denied {PASSWORD}")), redirect_stderr(err):
            self.assertEqual(adv.main(["--user-password", PASSWORD]), 2)
        self.assertNotIn(PASSWORD, err.getvalue())


if __name__ == "__main__":
    unittest.main()
