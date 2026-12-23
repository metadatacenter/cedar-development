"""Unit tests for the cross-tenant BOLA/IDOR replay harness."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cedar_bola_replay as bola


class CedarBolaReplayTest(unittest.TestCase):
    def test_plan_mode_covers_all_eleven_services_and_both_actors(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = bola.main(["--plan"])
        self.assertEqual(0, rc)
        doc = json.loads(buf.getvalue())
        self.assertGreater(doc["probeCount"], 400)
        services = {p["service"] for p in doc["probes"]}
        self.assertEqual(set(bola.SERVICE_PORTS.keys()), services)
        actors = {p["actor"] for p in doc["probes"]}
        self.assertIn("user2", actors)
        self.assertIn("anonymous", actors)
        self.assertIn("user1-no-service-key", actors)
        self.assertIn("user2-no-service-key", actors)

    def test_plan_includes_indirect_private_template_probes(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = bola.main(["--plan"])
        self.assertEqual(0, rc)
        ids = {p["id"] for p in json.loads(buf.getvalue())["probes"]}
        for expected in (
            "resource:indirect:create-instance-json-private-template:user2",
            "resource:indirect:create-instance-yaml-private-template:user2",
            "resource:indirect:validate-instance-json-private-template:user2",
            "resource:indirect:validate-instance-yaml-private-template:user2",
            "resource:indirect:validate-instance-composite-no-schema-private-template:user2",
        ):
            self.assertIn(expected, ids)

    def test_execute_probes_classifies_2xx_as_bola_and_5xx_as_server_error(self):
        probes = [
            bola.Probe("p-pass", "resource", "GET", "/templates/1", "user2", (401, 403, 404)),
            bola.Probe("p-bola", "resource", "GET", "/templates/2", "user2", (401, 403, 404)),
            bola.Probe("p-500", "resource", "GET", "/templates/3", "anonymous", (401, 403, 404)),
            bola.Probe("p-400", "resource", "POST", "/templates", "user2", (401, 403, 404)),
        ]
        responses = iter([
            (403, {}, "forbidden"),
            (200, {}, '{"secret": true}'),
            (500, {}, "boom"),
            (400, {}, "bad request"),
        ])

        class FakeClient:
            def request(self, method, url, **kwargs):
                return next(responses)

        bases = {"resource": "http://127.0.0.1:9007"}
        results = bola.execute_probes(FakeClient(), bases, probes, "tok1", "tok2")
        by_id = {r.id: r for r in results}
        self.assertEqual("pass", by_id["p-pass"].outcome)
        self.assertEqual("bola", by_id["p-bola"].outcome)
        self.assertEqual("server_error", by_id["p-500"].outcome)
        self.assertEqual("unexpected_status", by_id["p-400"].outcome)

    def test_resolve_service_bases_honors_env_overrides_and_http_local(self):
        bases = bola.resolve_service_bases(
            "metadatacenter.orgx",
            {"CEDAR_ARTIFACT_BASE": "http://172.19.0.5:9001/"},
            use_http_local=True,
        )
        self.assertEqual("http://172.19.0.5:9001", bases["artifact"])
        self.assertEqual("http://127.0.0.1:9007", bases["resource"])


if __name__ == "__main__":
    unittest.main()
