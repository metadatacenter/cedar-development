"""Unit tests for the Schemathesis OpenAPI fuzzing harness."""

import io
import json
import os
from contextlib import redirect_stdout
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
        step = workflow.split("- name: Run stateful mutation OpenAPI fuzzing", 1)[1].split("\n      - ", 1)[0]
        self.assertIn('"artifact"', step)
        self.assertIn("docker inspect", step)
        self.assertIn('CEDAR_ARTIFACT_BASE="http://$artifact_address:9001"', step)
        self.assertIn('"--include-mutations"', step)
        # The Docker profile reads unset variables, and under -u the first one ends the shell.
        before, profile = step.split("cedar-profile-docker.sh", 1)
        self.assertEqual("set +u", before.splitlines()[-2].strip())
        self.assertEqual("set -u", profile.splitlines()[1].strip())
        # Without the service key the artifact server answers its business routes with 401.
        self.assertIn('"--artifact-service-key-file"', step)
        self.assertIn('".cedar" / "secrets" / "artifact-service.sh"', step)
        # Nightly smoke also runs BOLA/IDOR replay and OWASP ZAP baseline on the disposable stack.
        self.assertIn('"$CEDAR_HOME/cedar-development/ops/testing/cedar_bola_replay.py"', workflow)
        self.assertIn('"$CEDAR_HOME/cedar-development/ops/testing/cedar_zap_baseline.py"', workflow)
        self.assertIn('"--exclude-bioportal"', step)
        self.assertIn("CEDAR_ADMIN_USER_API_KEY", step)
        with patch.dict("os.environ", {"CEDAR_ARTIFACT_BASE": "http://172.19.0.2:9001/"}):
            self.assertEqual("http://172.19.0.2:9001", fuzz.SERVICE_BY_NAME["artifact"].default_base_url(dict(os.environ)))

    def test_artifact_service_key_goes_only_to_artifact_and_is_redacted(self):
        key = "k" * 43
        with tempfile.TemporaryDirectory() as tmp:
            secrets = Path(tmp) / "artifact-service.sh"
            secrets.write_text("# Managed by cedarcli env artifact-key. Keep private.\n"
                               f'export CEDAR_ARTIFACT_SERVICE_API_KEY="{key}"\n'
                               'export CEDAR_ARTIFACT_SERVICE_PREVIOUS_API_KEY=""\n', encoding="utf-8")
            self.assertEqual(key, fuzz.read_artifact_service_key(secrets))
            home = Path(tmp) / "CEDAR"
            for name in ("artifact", "repo"):
                spec = fuzz.SERVICE_BY_NAME[name].spec_path(home)
                spec.parent.mkdir(parents=True)
                spec.write_text("openapi: 3.0.1\n", encoding="utf-8")
            printed = io.StringIO()
            with redirect_stdout(printed), patch.object(fuzz, "resolve_runner", return_value=["schemathesis"]):
                code = fuzz.main(["--cedar-home", str(home), "--service", "artifact", "--service", "repo",
                                  "--artifact-service-key-file", str(secrets), "--plan"])
            self.assertEqual(0, code)
            self.assertNotIn(key, printed.getvalue())
            plan = json.loads(printed.getvalue())
            self.assertTrue(plan["artifactServiceAuthenticated"])
            commands = {entry["service"]: " ".join(entry["command"]) for entry in plan["services"]}
            self.assertIn(f"{fuzz.ARTIFACT_SERVICE_HEADER}: <REDACTED>", commands["artifact"])
            self.assertNotIn(fuzz.ARTIFACT_SERVICE_HEADER, commands["repo"])

    def test_plan_redacts_the_artifact_service_key(self):
        key = "k" * 43
        cmd = fuzz.build_schemathesis_command(
            ["schemathesis"], Path("/tmp/swagger.yaml"), "http://127.0.0.1:9001",
            methods=fuzz.READ_ONLY_METHODS, checks=fuzz.DEFAULT_CHECKS, max_examples=5, seed=42,
            junit_path=Path("/tmp/junit.xml"), api_key="user-key", artifact_service_key=key)
        self.assertIn(f"{fuzz.ARTIFACT_SERVICE_HEADER}: {key}", cmd)
        redacted = " ".join(fuzz.redact_command(cmd))
        self.assertNotIn(key, redacted)
        self.assertNotIn("user-key", redacted)
        self.assertIn(f"{fuzz.ARTIFACT_SERVICE_HEADER}: <REDACTED>", redacted)

    def test_a_secrets_file_without_a_current_key_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            secrets = Path(tmp) / "artifact-service.sh"
            secrets.write_text('export CEDAR_ARTIFACT_SERVICE_API_KEY=""\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                fuzz.read_artifact_service_key(secrets)

    def test_include_mutations_enables_stateful_phase_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "CEDAR"
            spec = fuzz.SERVICE_BY_NAME["group"].spec_path(home)
            spec.parent.mkdir(parents=True)
            spec.write_text("openapi: 3.0.1\n", encoding="utf-8")
            printed = io.StringIO()
            with redirect_stdout(printed), patch.object(fuzz, "resolve_runner", return_value=["schemathesis"]):
                code = fuzz.main(["--cedar-home", str(home), "--service", "group", "--include-mutations", "--plan"])
            self.assertEqual(0, code)
            plan = json.loads(printed.getvalue())
            self.assertIn("POST", plan["methods"])
            self.assertIn("DELETE", plan["methods"])
            self.assertEqual(fuzz.DEFAULT_MUTATION_PHASES, plan["phases"])
            self.assertIn("--phases", plan["services"][0]["command"])
            self.assertIn("stateful", " ".join(plan["services"][0]["command"]))

    def test_exclude_bioportal_applies_only_to_terminology(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "CEDAR"
            for name in ("terminology", "group"):
                spec = fuzz.SERVICE_BY_NAME[name].spec_path(home)
                spec.parent.mkdir(parents=True)
                spec.write_text("openapi: 3.0.1\n", encoding="utf-8")
            printed = io.StringIO()
            with redirect_stdout(printed), patch.object(fuzz, "resolve_runner", return_value=["schemathesis"]):
                code = fuzz.main([
                    "--cedar-home", str(home),
                    "--service", "terminology",
                    "--service", "group",
                    "--exclude-bioportal",
                    "--plan",
                ])
            self.assertEqual(0, code)
            plan = json.loads(printed.getvalue())
            by_svc = {e["service"]: e["command"] for e in plan["services"]}
            self.assertIn("--exclude-path-regex", by_svc["terminology"])
            self.assertIn(fuzz.BIOPORTAL_EXCLUDE_REGEX, by_svc["terminology"])
            self.assertNotIn("--exclude-path-regex", by_svc["group"])


if __name__ == "__main__":
    unittest.main()
