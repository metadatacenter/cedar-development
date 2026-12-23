"""Unit tests for the OWASP ZAP baseline and NGINX security-header check harness."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cedar_zap_baseline as zap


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


if __name__ == "__main__":
    unittest.main()
