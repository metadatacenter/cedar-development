"""Unit tests for the Schemathesis OpenAPI fuzzing harness."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cedar_openapi_fuzz as fuzz


class CedarOpenApiFuzzTest(unittest.TestCase):
    def test_select_services_defaults_to_all_eleven(self):
        selected = fuzz.select_services([])
        self.assertEqual(11, len(selected))
        self.assertEqual(
            {
                "artifact", "repo", "terminology", "user", "resource",
                "group", "worker", "messaging", "openview", "monitor", "bridge",
            },
            {s.name for s in selected},
        )

    def test_select_services_rejects_unknown_name(self):
        with self.assertRaises(ValueError):
            fuzz.select_services(["nonexistent"])

    def test_read_only_is_default_and_api_key_is_redacted(self):
        cmd = fuzz.build_schemathesis_command(
            ["uvx", "schemathesis"],
            Path("/tmp/swagger.yaml"),
            "http://127.0.0.1:9007",
            methods=fuzz.READ_ONLY_METHODS,
            checks=fuzz.DEFAULT_CHECKS,
            max_examples=20,
            seed=42,
            junit_path=Path("/tmp/junit.xml"),
            api_key="super-secret-key",
            tls_verify=False,
        )
        self.assertIn("GET", cmd)
        self.assertNotIn("DELETE", cmd)
        self.assertIn("Authorization: apiKey super-secret-key", cmd)
        redacted = fuzz.redact_command(cmd)
        self.assertNotIn("super-secret-key", " ".join(redacted))
        self.assertIn("Authorization: apiKey <REDACTED>", redacted)

    def test_plan_mode_validates_all_real_openapi_specs(self):
        cedar_home = Path("/Users/martin/CEDAR")
        if not (cedar_home / "cedar-resource-server").is_dir():
            self.skipTest("Full CEDAR checkout not present")
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "key.txt"
            key_file.write_text("dummy-secret-for-redaction-test\n", encoding="utf-8")
            with patch("sys.stdout") as fake_out:
                chunks = []
                fake_out.write.side_effect = chunks.append
                rc = fuzz.main(
                    [
                        "--cedar-home", str(cedar_home),
                        "--service", "resource",
                        "--service", "terminology",
                        "--api-key-file", str(key_file),
                        "--plan",
                    ]
                )
            self.assertEqual(0, rc)
            output = "".join(chunks)
            self.assertNotIn("dummy-secret-for-redaction-test", output)
            doc = json.loads(output)
            self.assertTrue(doc["authenticated"])
            self.assertEqual(["GET", "HEAD", "OPTIONS"], doc["methods"])
            self.assertEqual(["resource", "terminology"], [s["service"] for s in doc["services"]])

    def test_nightly_smoke_reaches_the_artifact_server_at_its_container_address(self):
        # The Docker stack publishes no host port for the artifact server's REST API, so the
        # default of 127.0.0.1:9001 is refused and the pass fails without testing anything.
        workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/whole-stack-smoke.yml").read_text()
        step = workflow.split("- name: Run bounded read-only OpenAPI fuzzing", 1)[1].split("\n      - ", 1)[0]
        self.assertIn('"artifact"', step)
        self.assertIn("docker inspect", step)
        self.assertIn('CEDAR_ARTIFACT_BASE="http://$artifact_address:9001"', step)
        with patch.dict("os.environ", {"CEDAR_ARTIFACT_BASE": "http://172.19.0.2:9001/"}):
            self.assertEqual("http://172.19.0.2:9001", fuzz.SERVICE_BY_NAME["artifact"].default_base_url(dict(os.environ)))


if __name__ == "__main__":
    unittest.main()
