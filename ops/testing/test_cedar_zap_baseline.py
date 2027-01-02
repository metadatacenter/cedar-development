"""Unit tests for the OWASP ZAP baseline and NGINX security-header check harness."""

import contextlib
import io
import json
import os
import re
import shlex
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cedar_zap_baseline as zap


PASSWORD = "Pw-unit-9f3c2b"
TOKEN = "eyJ.unit-token-7d1e0a.sig"
SESSION_ID = "12345678-1234-4123-8123-123456789abc"

HARDENED_COMMON = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Resource-Policy": "same-origin",
}
PAGE_CSP = (
    "default-src 'none'; script-src 'self' 'sha256-AAAA'; style-src 'self' 'unsafe-inline'; "
    "connect-src 'self' https://terminology.metadatacenter.org https://bridge.metadatacenter.org; "
    "worker-src blob:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
RESOURCE_CSP = "default-src 'none'; frame-ancestors 'none'"

NGINX_COMMON = {
    "server": "nginx",
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "x-content-type-options": "nosniff",
    "x-frame-options": "SAMEORIGIN",
    "referrer-policy": "strict-origin-when-cross-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
}
NGINX_FRONTEND_CSP = "frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'"


def lower(headers):
    return {k.lower(): v for k, v in headers.items()}


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = zap.main(argv)
    return rc, out.getvalue(), err.getvalue()


def plan(argv):
    rc, out, _ = run_main(["--plan", *argv])
    assert rc == 0
    return json.loads(out), out


# ---------------------------------------------------------------- stub servers


class QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


class HardenedCeeHandler(QuietHandler):
    """Imitates the hardened cedar-cee-mcp session server."""

    LOOPBACK = {"127.0.0.1", "localhost", "[::1]"}

    def send_response(self, code, message=None):
        # No Server header, as the JDK server sends none.
        self.send_response_only(code, message)
        self.send_header("Date", self.date_time_string())

    def answer(self, status, body=b"", content_type="text/plain", cache="no-store", csp=RESOURCE_CSP):
        self.send_response(status)
        for name, value in HARDENED_COMMON.items():
            self.send_header(name, value)
        self.send_header("Content-Security-Policy", csp)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def own_origin(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def guarded(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host and host not in self.LOOPBACK:
            return False
        unsafe = self.command not in ("GET", "HEAD") or self.headers.get("Upgrade")
        origin = self.headers.get("Origin")
        return not (unsafe and origin is not None and origin != self.own_origin())

    def do_GET(self):
        if not self.guarded():
            return self.answer(403, b"forbidden")
        if self.path == "/health":
            return self.answer(200, b"ok")
        if self.path in ("/cee/cedar-embeddable-editor.js", "/vendor/cedar-design-tokens/custom-properties.css"):
            return self.answer(200, b"/* asset */", "text/javascript", cache="no-cache")
        if self.path == f"/s/{SESSION_ID}":
            return self.answer(200, b"<!doctype html><title>CEDAR</title>", "text/html", csp=PAGE_CSP)
        if self.path == f"/s/{SESSION_ID}/data":
            return self.answer(200, b"{}", "application/json")
        return self.answer(404, b"not found")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not self.guarded():
            return self.answer(403, b"forbidden")
        return self.answer(404, b"unknown session")


class CarelessCeeHandler(QuietHandler):
    """A server with none of the hardening: default Server header, no guard, exposed dotfiles."""

    def plain(self, status, body):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/.git/HEAD":
            return self.plain(200, b"ref: refs/heads/main\n")
        if self.path in ("/health", "/cee/cedar-embeddable-editor.js"):
            return self.plain(200, b"ok")
        return self.plain(404, b"not found")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        return self.plain(404, b"unknown session")


class TokenHandler(QuietHandler):
    requests = []

    def do_POST(self):
        form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        TokenHandler.requests.append((self.path, form))
        if form.get("password") == [PASSWORD]:
            body = json.dumps({"access_token": TOKEN, "token_type": "Bearer"}).encode()
            status = 200
        else:
            body = json.dumps({"error": "invalid_grant", "error_description": "Invalid user credentials"}).encode()
            status = 401
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextlib.contextmanager
def serving(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


# ---------------------------------------------------------------- existing NGINX behaviour


class CedarZapBaselineTest(unittest.TestCase):
    def test_plan_mode_lists_all_frontends_apis_and_rules(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = zap.main(["--plan"])
        self.assertEqual(0, rc)
        doc = json.loads(buf.getvalue())
        self.assertEqual(list(zap.FRONTEND_VHOSTS), doc["frontends"])
        self.assertEqual(list(zap.API_VHOSTS), doc["apis"])
        self.assertTrue(Path(doc["rules"]).is_file())
        self.assertGreater(doc["edgeCheckCount"], 80)

    def test_evaluate_frontend_headers_passes_when_all_required_headers_present(self):
        chk = zap.EdgeCheck("headers:frontend:workspace", "workspace", "/", "frontend-headers")
        headers = {
            "server": "nginx",
            "strict-transport-security": "max-age=31536000; includeSubDomains",
            "x-content-type-options": "nosniff",
            "x-frame-options": "SAMEORIGIN",
            "referrer-policy": "strict-origin-when-cross-origin",
            "permissions-policy": "camera=(), microphone=(), geolocation=()",
            "content-security-policy": "frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'",
        }
        res = zap.evaluate_edge_response(chk, 200, headers, "<!doctype html>")
        self.assertTrue(res.passed, res.detail)

    def test_evaluate_frontend_headers_flags_nginx_version_and_missing_csp(self):
        chk = zap.EdgeCheck("headers:frontend:workspace", "workspace", "/", "frontend-headers")
        headers = {
            "server": "nginx/1.31.10",
            "x-content-type-options": "nosniff",
        }
        res = zap.evaluate_edge_response(chk, 200, headers, "<!doctype html>")
        self.assertFalse(res.passed)
        self.assertIn("Server header leaks version", res.detail)
        self.assertIn("strict-transport-security", res.detail)
        self.assertIn("CSP missing frame-ancestors", res.detail)

    def test_evaluate_dotfile_flags_exposed_git_head(self):
        chk = zap.EdgeCheck("dotfile:api:resource:swagger-git-head", "resource", "/api/.git/HEAD", "dotfile")
        res = zap.evaluate_edge_response(chk, 200, {}, "ref: refs/heads/develop\n")
        self.assertFalse(res.passed)
        self.assertIn("exposed git metadata", res.detail)

        ok_res = zap.evaluate_edge_response(chk, 404, {"server": "nginx"}, "404 Not Found")
        self.assertTrue(ok_res.passed, ok_res.detail)

    def test_evaluate_artifact_closed_rejects_200(self):
        chk = zap.EdgeCheck("artifact:closed:healthcheck", "artifact", "/healthcheck", "artifact-closed")
        self.assertFalse(zap.evaluate_edge_response(chk, 200, {}, "{}").passed)
        self.assertTrue(zap.evaluate_edge_response(chk, 404, {"server": "nginx"}, "404").passed)

    def test_vhost_only_zap_command_is_unchanged(self):
        cmd = zap.build_zap_command(
            vhost="workspace",
            host="metadatacenter.orgx",
            port=443,
            report_dir=Path("/tmp/r"),
            rules_filename="zap-baseline-rules.tsv",
            zap_image="img",
            docker_network=None,
            add_host_ip="host-gateway",
            all_vhosts=["auth", "workspace"],
            minutes=1,
        )
        self.assertEqual(
            [
                "docker", "run", "--rm",
                "--add-host", "auth.metadatacenter.orgx:host-gateway",
                "--add-host", "workspace.metadatacenter.orgx:host-gateway",
                "-v", "/tmp/r:/zap/wrk:rw", "img", "zap-baseline.py",
                "-t", "https://workspace.metadatacenter.orgx/",
                "-c", "zap-baseline-rules.tsv", "-m", "1", "-I",
                "-J", "zap-workspace.json", "-w", "zap-workspace.md",
            ],
            cmd,
        )


# ---------------------------------------------------------------- reports


class ReportScrubTest(unittest.TestCase):
    def test_a_report_another_user_wrote_is_still_scrubbed(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "zap-x.md"
            report.write_text("Authorization: s3cret-token", encoding="utf-8")
            report.chmod(0o444)  # As a file the container owns is to this process: readable only.
            zap._scrub_file(report, ["s3cret-token"])
            self.assertNotIn("s3cret-token", report.read_text(encoding="utf-8"))
            self.assertEqual([report.name], [path.name for path in Path(directory).iterdir()])


# ---------------------------------------------------------------- rules file


class RulesFileTest(unittest.TestCase):
    LEVELS = {"IGNORE", "WARN", "FAIL", "INFO", "OUTOFSCOPE"}

    def rows(self):
        for line in zap.DEFAULT_RULES.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                yield line

    def test_every_rule_line_has_three_fields_and_a_known_level(self):
        levels: dict[str, str] = {}
        for line in self.rows():
            fields = line.split("\t")
            self.assertEqual(3, len(fields), repr(line))
            rule_id, level, third = fields
            self.assertRegex(rule_id, r"^(\d+|\*)$")
            self.assertIn(level, self.LEVELS, line)
            self.assertTrue(third.strip(), line)
            if level == "OUTOFSCOPE":
                continue
            self.assertNotIn(rule_id, levels, f"rule {rule_id} has two levels")
            levels[rule_id] = level

    def test_out_of_scope_patterns_cover_only_keycloak(self):
        rows = [line.split("\t") for line in self.rows()]
        patterns = {rule: re.compile(pattern) for rule, level, pattern in rows if level == "OUTOFSCOPE"}
        realm = "https://auth.metadatacenter.orgx/realms/CEDAR"
        frame = f"{realm}/protocol/openid-connect/login-status-iframe.html"
        # zap-baseline.py applies each pattern with match(), from the start of the URL.
        covered = {"10038": (f"{realm}/.well-known", f"{realm}/.well-known/openid-configuration"),
                   "10020": (frame, f"{frame}?version=abc")}
        self.assertEqual(set(covered), set(patterns))
        everywhere_else = (f"{realm}/account/", f"{realm}/protocol/openid-connect/auth", f"{frame}/more",
                           "https://workspace.metadatacenter.orgx/", "https://resource.metadatacenter.orgx/auth.x/",
                           "https://workspace.metadatacenter.orgx/realms/CEDAR/protocol/openid-connect/login-status-iframe.html")
        for rule, pattern in patterns.items():
            for url in covered[rule]:
                self.assertTrue(pattern.match(url), f"{rule} {url}")
            for url in everywhere_else:
                self.assertIsNone(pattern.match(url), f"{rule} {url}")

    def test_keycloak_advisory_rules_are_listed(self):
        levels = {line.split("\t")[0]: line.split("\t")[1] for line in self.rows() if "OUTOFSCOPE" not in line}
        for rule_id in ("10054", "10098", "10202"):
            self.assertEqual("WARN", levels.get(rule_id), rule_id)
        self.assertEqual("FAIL", levels["10063"], "Permissions-Policy still fails everywhere but auth")


# ---------------------------------------------------------------- Keycloak ZAP targets


class AuthZapPlanTest(unittest.TestCase):
    def test_include_auth_zap_adds_discovery_and_account_scans(self):
        doc, _ = plan(["--include-auth-zap", "--keycloak-realm", "Lab"])
        self.assertTrue(doc["includeAuthZap"])
        self.assertEqual(list(zap.FRONTEND_VHOSTS) + ["auth-discovery", "auth-account"], doc["zapTargets"])
        scans = {c["id"]: c for c in doc["zapCommands"]}
        discovery, account = scans["auth-discovery"], scans["auth-account"]
        self.assertEqual("https://auth.metadatacenter.orgx/realms/Lab/.well-known/openid-configuration", discovery["target"])
        self.assertEqual("https://auth.metadatacenter.orgx/realms/Lab/account/", account["target"])
        self.assertIn("zap-auth-account.json", account["command"])
        self.assertIn("zap-auth-discovery.md", discovery["command"])
        self.assertIn("zap-baseline-rules.tsv", account["command"])
        self.assertNotIn("-z", account["command"])

    def test_auth_scans_keep_a_non_default_port(self):
        doc, _ = plan(["--include-auth-zap", "--port", "8443"])
        targets = {c["id"]: c["target"] for c in doc["zapCommands"]}
        self.assertEqual("https://auth.metadatacenter.orgx:8443/realms/CEDAR/account/", targets["auth-account"])

    def test_without_the_flag_no_auth_scan_runs(self):
        doc, _ = plan([])
        self.assertFalse(any(t.startswith("auth-") for t in doc["zapTargets"]))
        self.assertIsNone(doc["auth"])
        self.assertIsNone(doc["ceeMcp"])


# ---------------------------------------------------------------- cedar-cee-mcp


class CeeMcpTest(unittest.TestCase):
    def test_parse_base_and_session_urls(self):
        base = zap.parse_cee_mcp_url("http://127.0.0.1:49213")
        self.assertEqual(("127.0.0.1", 49213, "http://127.0.0.1:49213", None), (base.host, base.port, base.origin, base.session_id))
        session = zap.parse_cee_mcp_url(f"http://127.0.0.1:49213/s/{SESSION_ID}")
        self.assertEqual(SESSION_ID, session.session_id)
        with self.assertRaises(ValueError):
            zap.parse_cee_mcp_url("127.0.0.1:49213")

    def test_session_url_adds_page_and_data_checks(self):
        base_checks = zap.build_cee_mcp_checks(zap.parse_cee_mcp_url("http://127.0.0.1:1"))
        session_checks = zap.build_cee_mcp_checks(zap.parse_cee_mcp_url(f"http://127.0.0.1:1/s/{SESSION_ID}"))
        self.assertEqual(len(base_checks) + 2, len(session_checks))
        page = [c for c in session_checks if c.kind == "cee-page"]
        self.assertEqual([f"/s/{SESSION_ID}"], [c.path for c in page])
        self.assertFalse(any(c.kind == "cee-page" for c in base_checks))
        self.assertEqual(len({c.id for c in session_checks}), len(session_checks), "check ids are unique")

    def test_probes_carry_the_hostile_headers(self):
        checks = {c.id: c for c in zap.build_cee_mcp_checks(zap.parse_cee_mcp_url("http://127.0.0.1:4321"))}
        self.assertEqual((("Host", zap.CEE_REBIND_HOST),), checks["cee:probe:dns-rebinding"].headers)
        self.assertEqual((403,), checks["cee:probe:dns-rebinding"].expect)
        ws = dict(checks["cee:probe:cross-site-websocket"].headers)
        self.assertEqual("websocket", ws["Upgrade"])
        self.assertEqual(zap.CEE_FOREIGN_ORIGIN, ws["Origin"])
        submit = checks["cee:probe:cross-site-submit"]
        self.assertEqual(("POST", "{}", (403,)), (submit.method, submit.body, submit.expect))
        control = checks["cee:probe:same-origin-submit"]
        self.assertEqual("http://127.0.0.1:4321", dict(control.headers)["Origin"])
        self.assertEqual((404,), control.expect)

    def test_plan_lists_cee_checks_and_a_host_network_zap_scan(self):
        url = f"http://127.0.0.1:12345/s/{SESSION_ID}"
        doc, _ = plan(["--cee-mcp-url", url])
        self.assertEqual({"url": url, "origin": "http://127.0.0.1:12345", "sessionChecked": True}, doc["ceeMcp"])
        self.assertEqual(len(zap.build_cee_mcp_checks(zap.parse_cee_mcp_url(url))), doc["ceeMcpCheckCount"])
        cee = [c for c in doc["zapCommands"] if c["id"] == "cee-mcp"]
        self.assertEqual(1, len(cee))
        cmd = cee[0]["command"]
        self.assertEqual(["--network", "host"], cmd[3:5])
        self.assertNotIn("--add-host", cmd)
        self.assertEqual(url, cmd[cmd.index("-t") + 1])
        self.assertIn("zap-cee-mcp.json", cmd)

    def test_skip_zap_and_skip_nginx_leave_only_the_cee_checks(self):
        doc, _ = plan(["--cee-mcp-url", "http://127.0.0.1:12345", "--skip-zap", "--skip-nginx"])
        self.assertEqual([], doc["zapCommands"])
        self.assertEqual(0, doc["edgeCheckCount"])
        self.assertGreater(doc["ceeMcpCheckCount"], 10)

    def test_invalid_url_is_a_usage_error(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            zap.parse_args(["--cee-mcp-url", "ftp://127.0.0.1:1"])
        self.assertEqual(2, raised.exception.code)


class CeeEvaluateTest(unittest.TestCase):
    def check(self, kind, path="/health", expect=(200,)):
        return zap.EdgeCheck(f"cee:{kind}", zap.CEE_VHOST, path, kind, expect=expect)

    def headers(self, cache="no-store", csp=RESOURCE_CSP, **extra):
        return lower({**HARDENED_COMMON, "Content-Security-Policy": csp, "Cache-Control": cache, **extra})

    def test_hardened_responses_pass(self):
        cases = [
            ("cee-headers", 200, self.headers()),
            ("cee-static", 200, self.headers(cache="no-cache")),
            ("cee-page", 200, self.headers(csp=PAGE_CSP)),
        ]
        for kind, status, headers in cases:
            with self.subTest(kind=kind):
                res = zap.evaluate_edge_response(self.check(kind), status, headers, "")
                self.assertTrue(res.passed, res.detail)

    def test_missing_nosniff_fails(self):
        headers = self.headers()
        del headers["x-content-type-options"]
        res = zap.evaluate_edge_response(self.check("cee-headers"), 200, headers, "")
        self.assertFalse(res.passed)
        self.assertIn("x-content-type-options", res.detail)

    def test_weak_values_fail(self):
        for name, value in [
            ("x-frame-options", "SAMEORIGIN"),
            ("referrer-policy", "no-referrer-when-downgrade"),
            ("cross-origin-resource-policy", "cross-origin"),
            ("content-security-policy", "frame-ancestors *"),
        ]:
            with self.subTest(header=name):
                res = zap.evaluate_edge_response(self.check("cee-headers"), 200, {**self.headers(), name: value}, "")
                self.assertFalse(res.passed)
                self.assertIn(name, res.detail)

    def test_referrer_policy_fallback_list_ends_in_no_referrer(self):
        headers = {**self.headers(), "referrer-policy": "same-origin, no-referrer"}
        self.assertTrue(zap.evaluate_edge_response(self.check("cee-headers"), 200, headers, "").passed)

    def test_server_version_and_powered_by_fail(self):
        for extra in ({"server": "Jetty(9.4)"}, {"server": "BaseHTTP/0.6"}, {"x-powered-by": "Java"}):
            with self.subTest(extra=extra):
                res = zap.evaluate_edge_response(self.check("cee-headers"), 200, {**self.headers(), **extra}, "")
                self.assertFalse(res.passed)
        bare = zap.evaluate_edge_response(self.check("cee-headers"), 200, {**self.headers(), "server": "cee"}, "")
        self.assertTrue(bare.passed, bare.detail)

    def test_cache_control_is_required(self):
        res = zap.evaluate_edge_response(self.check("cee-headers"), 200, self.headers(cache="max-age=600"), "")
        self.assertIn("Cache-Control must contain no-store", res.detail)
        res = zap.evaluate_edge_response(self.check("cee-static"), 200, self.headers(cache="max-age=600"), "")
        self.assertIn("Cache-Control must contain no-cache", res.detail)

    def test_page_csp_with_unsafe_script_sources_fails(self):
        for weak in ("script-src 'self' 'unsafe-inline'", "script-src 'self' 'unsafe-eval'"):
            csp = PAGE_CSP.replace("script-src 'self' 'sha256-AAAA'", weak)
            with self.subTest(csp=weak):
                res = zap.evaluate_edge_response(self.check("cee-page"), 200, self.headers(csp=csp), "")
                self.assertFalse(res.passed)
                self.assertIn("script-src allows", res.detail)

    def test_page_csp_missing_directives_fails(self):
        res = zap.evaluate_edge_response(self.check("cee-page"), 200, self.headers(csp=RESOURCE_CSP), "")
        for directive in ("script-src", "object-src", "base-uri", "form-action"):
            self.assertIn(f"page CSP missing {directive}", res.detail)

    def test_unexpected_status_fails(self):
        res = zap.evaluate_edge_response(self.check("cee-headers", expect=(404,)), 200, self.headers(), "")
        self.assertIn("HTTP 200, expected 404", res.detail)

    def test_traversal_probe_must_be_refused(self):
        chk = self.check("cee-probe", "/vendor/cedar-design-tokens/../session.html", zap.CEE_BLOCKED_PROBE_STATUSES)
        for status in (400, 403, 404):
            self.assertTrue(zap.evaluate_edge_response(chk, status, {}, "not found").passed)
        res = zap.evaluate_edge_response(chk, 200, {}, "<!DOCTYPE html><title>CEDAR</title>")
        self.assertFalse(res.passed)
        self.assertIn("HTTP 200", res.detail)
        self.assertIn("discloses a file", res.detail)
        self.assertFalse(zap.evaluate_edge_response(chk, 500, {}, "").passed)

    def test_websocket_upgrade_fails(self):
        chk = self.check("cee-probe", f"/s/{zap.CEE_UNKNOWN_SESSION}", (403,))
        res = zap.evaluate_edge_response(chk, 101, {"upgrade": "websocket"}, "")
        self.assertFalse(res.passed)
        self.assertIn("WebSocket", res.detail)
        self.assertTrue(zap.evaluate_edge_response(chk, 403, self.headers(), "forbidden").passed)
        self.assertFalse(zap.evaluate_edge_response(chk, 404, self.headers(), "").passed)


class CeeEndToEndTest(unittest.TestCase):
    def run_against(self, handler, url_suffix=""):
        with serving(handler) as base, tempfile.TemporaryDirectory() as out:
            rc, stdout, _ = run_main(
                ["--skip-nginx", "--skip-zap", "--cee-mcp-url", base + url_suffix, "--output", out]
            )
            summary = json.loads((Path(out) / "summary.json").read_text())
        return rc, stdout, summary

    def test_hardened_server_passes_every_check(self):
        rc, stdout, summary = self.run_against(HardenedCeeHandler, f"/s/{SESSION_ID}")
        self.assertEqual([], summary["edgeFailures"], stdout)
        self.assertEqual(0, rc)
        expected = len(zap.build_cee_mcp_checks(zap.parse_cee_mcp_url(f"http://127.0.0.1:1/s/{SESSION_ID}")))
        self.assertEqual({"total": expected, "passed": expected, "failed": 0}, summary["edgeSummary"])
        self.assertEqual(summary["edgeSummary"], summary["edgeSummaryByGroup"]["ceeMcp"])
        self.assertEqual(0, summary["edgeSummaryByGroup"]["nginx"]["total"])

    def test_careless_server_fails_the_right_checks(self):
        rc, stdout, summary = self.run_against(CarelessCeeHandler)
        self.assertEqual(1, rc)
        failures = {f["id"]: f["detail"] for f in summary["edgeFailures"]}
        self.assertIn("Server header leaks version", failures["cee:headers:health"])
        self.assertIn("x-frame-options", failures["cee:headers:health"])
        self.assertIn("HTTP 200", failures["cee:probe:git-head"])
        self.assertIn("HTTP 200", failures["cee:probe:dns-rebinding"])
        self.assertIn("HTTP 404, expected 403", failures["cee:probe:cross-site-submit"])
        self.assertIn("HTTP 404, expected 403", failures["cee:probe:cross-site-websocket"])
        self.assertIn("[EDGE FAIL] cee:probe:git-head", stdout)
        # The default Python Server header leaks a version on every response, so even the probes
        # whose status is right fail, on that ground alone.
        for check_id in ("cee:probe:same-origin-submit", "cee:probe:encoded-dotdot"):
            self.assertIn("Server header leaks version", failures[check_id])
            self.assertNotIn("expected", failures[check_id])


# ---------------------------------------------------------------- authenticated checks


class AuthArgsTest(unittest.TestCase):
    def test_auth_zap_requires_a_user(self):
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as raised:
            zap.parse_args(["--auth-zap"])
        self.assertEqual(2, raised.exception.code)
        self.assertIn("--auth-zap requires --auth-user", err.getvalue())

    def test_a_run_requires_a_password(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CEDAR_AUTH_PASSWORD", None)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                zap.parse_args(["--auth-user", "test1@test.com"])

    def test_password_may_come_from_the_environment(self):
        with mock.patch.dict(os.environ, {"CEDAR_AUTH_PASSWORD": PASSWORD}):
            args = zap.parse_args(["--auth-user", "test1@test.com"])
        self.assertEqual(PASSWORD, args.auth_password)

    def test_keycloak_defaults(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in ("CEDAR_KEYCLOAK_BASE", "CEDAR_KEYCLOAK_REALM"):
                os.environ.pop(name, None)
            args = zap.parse_args([])
        self.assertEqual(("http://127.0.0.1:8080", "CEDAR", "cedar-e2e"), (args.keycloak_base, args.keycloak_realm, args.keycloak_client))


class AuthPlanTest(unittest.TestCase):
    def test_plan_never_contains_the_password(self):
        doc, out = plan(["--auth-user", "test1@test.com", "--auth-password", PASSWORD, "--auth-zap",
                         "--include-auth-zap", "--cee-mcp-url", "http://127.0.0.1:12345"])
        self.assertNotIn(PASSWORD, out)
        self.assertEqual(
            {
                "user": "test1@test.com",
                "passwordSupplied": True,
                "keycloakBase": doc["auth"]["keycloakBase"],
                "realm": doc["auth"]["realm"],
                "clientId": "cedar-e2e",
                "tokenEndpoint": f"{doc['auth']['keycloakBase'].rstrip('/')}/realms/{doc['auth']['realm']}/protocol/openid-connect/token",
                "zapAuthHeader": True,
            },
            doc["auth"],
        )
        self.assertEqual(len(zap.AUTH_API_ROUTES) * 2 + len(zap.AUTH_FRONTEND_ROUTES), doc["authEdgeCheckCount"])

    def test_auth_zap_sends_a_redacted_replacer_to_every_cedar_scan_but_not_cee(self):
        doc, out = plan(["--auth-user", "u", "--auth-password", PASSWORD, "--auth-zap", "--include-auth-zap",
                         "--cee-mcp-url", "http://127.0.0.1:12345"])
        self.assertIn("Bearer <redacted>", out)
        api_ids = [f"api-{r.vhost}" for r in zap.AUTH_API_ROUTES]
        for scan_id in list(zap.FRONTEND_VHOSTS) + ["auth-discovery", "auth-account"] + api_ids:
            with self.subTest(scan=scan_id):
                cmd = next(c["command"] for c in doc["zapCommands"] if c["id"] == scan_id)
                z = cmd[cmd.index("-z") + 1]
                self.assertIn("replacer.full_list(0).matchstr=Authorization", z)
                self.assertIn("Bearer <redacted>", z)
        cee = next(c["command"] for c in doc["zapCommands"] if c["id"] == "cee-mcp")
        self.assertNotIn("-z", cee)
        resource = next(c for c in doc["zapCommands"] if c["id"] == "api-resource")
        self.assertEqual("https://resource.metadatacenter.orgx/search?q=a&limit=1", resource["target"])

    def test_auth_user_without_auth_zap_adds_no_header_to_zap(self):
        doc, out = plan(["--auth-user", "u"])
        self.assertNotIn("replacer", out)
        self.assertFalse(doc["auth"]["passwordSupplied"])
        self.assertFalse(any(t.startswith("api-") for t in doc["zapTargets"]))


class RedactionTest(unittest.TestCase):
    def test_redact_command_replaces_every_secret(self):
        cmd = ["docker", f"-z replacement=Bearer {TOKEN}", f"{PASSWORD}{PASSWORD}", "plain"]
        self.assertEqual(
            ["docker", "-z replacement=Bearer <redacted>", "<redacted><redacted>", "plain"],
            zap.redact_command(cmd, [TOKEN, PASSWORD, ""]),
        )

    def test_auth_options_survive_shlex_and_limit_the_header_to_cedar_hosts(self):
        z = zap.build_zap_auth_options(TOKEN, "metadatacenter.orgx", 443)
        argv = shlex.split(z)
        self.assertEqual(["-config"] * 7, argv[0::2])
        config = dict(item.split("=", 1) for item in argv[1::2])
        self.assertEqual(f"Bearer {TOKEN}", config["replacer.full_list(0).replacement"])
        self.assertEqual("REQ_HEADER", config["replacer.full_list(0).matchtype"])
        self.assertEqual("false", config["replacer.full_list(0).regex"])
        url = re.compile(config["replacer.full_list(0).url"])
        self.assertTrue(url.match("https://resource.metadatacenter.orgx/search?q=a"))
        self.assertTrue(url.match("https://auth.metadatacenter.orgx:443/realms/CEDAR/account/"))
        self.assertFalse(url.match("https://evil.example/metadatacenter.orgx/"))
        self.assertFalse(url.match("http://127.0.0.1:49213/s/x"))
        self.assertFalse(url.match("https://metadatacenter.orgx.evil.example/"))
        custom = dict(item.split("=", 1) for item in shlex.split(zap.build_zap_auth_options(TOKEN, "h.test", 8443))[1::2])
        self.assertTrue(re.match(custom["replacer.full_list(0).url"], "https://user.h.test:8443/users/me"))
        self.assertFalse(re.match(custom["replacer.full_list(0).url"], "https://user.h.test/users/me"))

    def test_zap_command_appends_the_options(self):
        cmd = zap.build_zap_command(
            vhost="resource", scan_id="api-resource", target_path="/search?q=a&limit=1", host="h", port=443,
            report_dir=Path("/r"), rules_filename="rules.tsv", zap_image="img", docker_network=None,
            add_host_ip=None, all_vhosts=[], minutes=1, zap_options="-config a=b",
        )
        self.assertEqual(["-z", "-config a=b"], cmd[-2:])
        self.assertIn("https://resource.h/search?q=a&limit=1", cmd)
        self.assertIn("zap-api-resource.json", cmd)


class TokenFetchTest(unittest.TestCase):
    def fetch(self):
        return zap.fetch_keycloak_token(
            keycloak_base="http://127.0.0.1:8080/", realm="CEDAR", client_id="cedar-e2e",
            username="test1@test.com", password=PASSWORD, insecure_tls=False,
        )

    def test_password_grant_form(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({"access_token": TOKEN}).encode()
        with mock.patch.object(zap.urllib.request, "urlopen", return_value=response) as urlopen:
            self.assertEqual(TOKEN, self.fetch())
        request = urlopen.call_args.args[0]
        self.assertEqual("http://127.0.0.1:8080/realms/CEDAR/protocol/openid-connect/token", request.full_url)
        self.assertEqual("POST", request.get_method())
        form = urllib.parse.parse_qs(request.data.decode())
        self.assertEqual(
            {"grant_type": ["password"], "client_id": ["cedar-e2e"], "username": ["test1@test.com"], "password": [PASSWORD]},
            form,
        )
        self.assertIsNone(urlopen.call_args.kwargs["context"], "a plain-HTTP base needs no TLS context")

    def test_http_error_names_the_user_but_not_the_password(self):
        error = urllib.error.HTTPError(
            "http://127.0.0.1:8080/realms/CEDAR/protocol/openid-connect/token", 401, "Unauthorized", {},
            io.BytesIO(f'{{"error":"invalid_grant","echo":"{PASSWORD}"}}'.encode()),
        )
        with mock.patch.object(zap.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(zap.TokenError) as raised:
                self.fetch()
        message = str(raised.exception)
        self.assertEqual("Keycloak token request for test1@test.com failed: HTTP 401", message)
        self.assertNotIn(PASSWORD, message)
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__ or raised.exception.__context__ is None)

    def test_network_error_and_missing_token(self):
        with mock.patch.object(zap.urllib.request, "urlopen", side_effect=urllib.error.URLError(ConnectionRefusedError())):
            with self.assertRaisesRegex(zap.TokenError, "ConnectionRefusedError"):
                self.fetch()
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'{"error":"nope"}'
        with mock.patch.object(zap.urllib.request, "urlopen", return_value=response):
            with self.assertRaisesRegex(zap.TokenError, "no access_token"):
                self.fetch()


class AuthEvaluateTest(unittest.TestCase):
    def test_auth_required_needs_401(self):
        chk = zap.EdgeCheck("auth-required:user", "user", "/users/me", "auth-required", expect=(401,))
        self.assertTrue(zap.evaluate_edge_response(chk, 401, {}, "").passed)
        res = zap.evaluate_edge_response(chk, 200, {}, "{}")
        self.assertFalse(res.passed)
        self.assertIn("answers without credentials", res.detail)

    def test_auth_api_requires_headers_and_storage_ban(self):
        chk = zap.EdgeCheck("auth-api:user", "user", "/users/me", "auth-api", expect=(200,), authenticated=True)
        missing = zap.evaluate_edge_response(chk, 200, dict(NGINX_COMMON), "{}")
        self.assertFalse(missing.passed)
        self.assertIn("Cache-Control must contain no-store or private", missing.detail)
        for cache in ("no-store", "private, max-age=0"):
            res = zap.evaluate_edge_response(chk, 200, {**NGINX_COMMON, "cache-control": cache}, "{}")
            self.assertTrue(res.passed, res.detail)
        rejected = zap.evaluate_edge_response(chk, 401, {**NGINX_COMMON, "cache-control": "no-store"}, "")
        self.assertIn("token was not accepted", rejected.detail)
        leak = zap.evaluate_edge_response(chk, 200, {**NGINX_COMMON, "server": "nginx/1.29.8", "cache-control": "no-store"}, "")
        self.assertIn("Server header leaks version", leak.detail)

    def test_monitor_accepts_forbidden(self):
        route = next(r for r in zap.AUTH_API_ROUTES if r.vhost == "monitor")
        chk = zap.EdgeCheck("auth-api:monitor", "monitor", route.path, "auth-api", expect=route.expect, authenticated=True)
        self.assertTrue(zap.evaluate_edge_response(chk, 403, {**NGINX_COMMON, "cache-control": "no-store"}, "").passed)

    def test_auth_frontend_requires_csp_and_no_store(self):
        chk = zap.EdgeCheck("auth-frontend:workspace", "workspace", "/", "auth-frontend", expect=(200,), authenticated=True)
        good = {**NGINX_COMMON, "content-security-policy": NGINX_FRONTEND_CSP, "cache-control": "no-store"}
        self.assertTrue(zap.evaluate_edge_response(chk, 200, good, "").passed)
        res = zap.evaluate_edge_response(chk, 200, {**good, "cache-control": "private"}, "")
        self.assertIn("Cache-Control must contain no-store", res.detail)
        res = zap.evaluate_edge_response(chk, 200, {**good, "content-security-policy": ""}, "")
        self.assertIn("CSP missing frame-ancestors", res.detail)

    def test_route_paths_quote_the_probe_template(self):
        checks = {c.id: c for c in zap.build_auth_edge_checks("metadatacenter.orgx")}
        quoted = "https%3A%2F%2Frepo.metadatacenter.orgx%2Ftemplates%2F00000000-0000-0000-0000-000000000000"
        self.assertEqual(f"/templates/{quoted}", checks["auth-api:repo"].path)
        self.assertEqual(f"/datacite/doi-metadata/{quoted}", checks["auth-required:bridge"].path)
        self.assertFalse(checks["auth-required:bridge"].authenticated)
        self.assertTrue(checks["auth-api:bridge"].authenticated)
        self.assertEqual({"workspace", "designer", "monitoring", "bridging"},
                         {c.vhost for c in checks.values() if c.kind == "auth-frontend"})


class AuthEndToEndTest(unittest.TestCase):
    def setUp(self):
        TokenHandler.requests = []
        self.calls = []

    def fake_request(self, cache="no-store", echo_token=False):
        def request(**kwargs):
            headers = kwargs["headers"]
            self.calls.append((headers["Host"], kwargs["path"], dict(headers)))
            authorization = headers.get("Authorization")
            common = {**NGINX_COMMON, "content-security-policy": NGINX_FRONTEND_CSP}
            if echo_token and authorization:
                common["cache-control"] = f"bad {authorization}"
            elif cache:
                common["cache-control"] = cache
            if authorization is None:
                return 401, common, ""
            return (403 if headers["Host"].startswith("monitor.") else 200), common, "{}"

        return request

    def run_auth(self, request, password=PASSWORD):
        with serving(TokenHandler) as keycloak, tempfile.TemporaryDirectory() as out, \
                mock.patch.object(zap, "http_request", side_effect=request):
            rc, stdout, stderr = run_main([
                "--skip-nginx", "--skip-zap", "--auth-user", "test1@test.com", "--auth-password", password,
                "--keycloak-base", keycloak, "--keycloak-realm", "Unit", "--output", out,
            ])
            summary_path = Path(out) / "summary.json"
            summary = summary_path.read_text() if summary_path.exists() else ""
        return rc, stdout, stderr, summary

    def test_token_reaches_authenticated_checks_only_and_is_never_written(self):
        rc, stdout, stderr, summary = self.run_auth(self.fake_request())
        self.assertEqual(0, rc, stdout)
        path, form = TokenHandler.requests[0]
        self.assertEqual("/realms/Unit/protocol/openid-connect/token", path)
        self.assertEqual(["cedar-e2e"], form["client_id"])
        anonymous = [c for c in self.calls if "Authorization" not in c[2]]
        signed = [c for c in self.calls if "Authorization" in c[2]]
        self.assertEqual(len(zap.AUTH_API_ROUTES), len(anonymous))
        self.assertEqual(len(zap.AUTH_API_ROUTES) + len(zap.AUTH_FRONTEND_ROUTES), len(signed))
        self.assertTrue(all(c[2]["Authorization"] == f"Bearer {TOKEN}" for c in signed))
        self.assertIn("workspace.metadatacenter.orgx", {c[0] for c in signed})
        for text in (stdout, stderr, summary):
            self.assertNotIn(TOKEN, text)
            self.assertNotIn(PASSWORD, text)
        doc = json.loads(summary)
        self.assertEqual(doc["edgeSummary"], doc["edgeSummaryByGroup"]["auth"])
        self.assertEqual("test1@test.com", doc["auth"]["user"])

    def test_missing_cache_control_fails_and_echoed_tokens_are_redacted(self):
        rc, stdout, _, summary = self.run_auth(self.fake_request(cache=None))
        self.assertEqual(1, rc)
        self.assertIn("Cache-Control must contain no-store or private", summary)

        rc, stdout, stderr, summary = self.run_auth(self.fake_request(echo_token=True))
        self.assertEqual(1, rc)
        self.assertIn("<redacted>", summary)
        for text in (stdout, stderr, summary):
            self.assertNotIn(TOKEN, text)

    def test_rejected_credentials_stop_the_run_without_echoing_the_password(self):
        rc, stdout, stderr, summary = self.run_auth(self.fake_request(), password="wrong-" + PASSWORD)
        self.assertEqual(2, rc)
        self.assertIn("Keycloak token request for test1@test.com failed: HTTP 401", stderr)
        self.assertEqual([], self.calls)
        self.assertEqual("", summary)
        for text in (stdout, stderr):
            self.assertNotIn(PASSWORD, text)


if __name__ == "__main__":
    unittest.main()
