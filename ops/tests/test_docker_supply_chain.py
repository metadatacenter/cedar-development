import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "build"))

import docker_supply_chain  # noqa: E402
import docker_train  # noqa: E402


VERSION = "3.0.16-dev.20261229.2300"


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _make_completion(state: Path) -> dict:
    config = docker_train.load_json(docker_train.DEFAULT_CONFIG)
    images = []
    for idx, image in enumerate(docker_train.core_images(config), start=1):
        ref = docker_train.reference_for(config, image, VERSION)
        images.append({
            "image": image,
            "reference": ref,
            "digest": f"sha256:{idx:064x}",
            "platform": "linux/amd64",
            "platforms": ["linux/amd64", "linux/arm64"],
            "sourceRevision": "b" * 40,
        })
    completion = {
        "schemaVersion": 3,
        "version": VERSION,
        "sourceManifestSha256": "a" * 64,
        "npmPlanSha256": "d" * 64,
        "frontendManifestSha256": "e" * 64,
        "backendManifestSha256": "f" * 64,
        "images": images,
    }
    _write_json(state / "docker" / "completed" / f"{VERSION}.json", completion)
    return completion


class DockerSupplyChainTest(unittest.TestCase):
    def test_gate_generates_sboms_provenance_and_blocks_unwaived_criticals(self):
        docker_build = Path(__file__).resolve().parents[3] / "cedar-docker-build"
        if not docker_build.is_dir():
            self.skipTest("sibling cedar-docker-build checkout not present")

        for inject_critical in (False, True):
            with self.subTest(inject_critical=inject_critical), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                state = root / "state"
                output = root / "evidence"
                _make_completion(state)

                def fake_run(cmd, **_kwargs):
                    if cmd[:2] == ["docker", "image"] and cmd[2] == "inspect":
                        return argparse.Namespace(returncode=0, stdout="[]", stderr="")
                    if cmd[:2] == ["trivy", "image"]:
                        out_idx = cmd.index("--output") + 1
                        out_path = Path(cmd[out_idx])
                        fmt = cmd[cmd.index("--format") + 1]
                        if fmt == "cyclonedx":
                            _write_json(out_path, {"bomFormat": "CycloneDX", "specVersion": "1.5"})
                        else:
                            vulns = []
                            if inject_critical and "cedar-infra-nginx" in out_path.name:
                                vulns.append({"VulnerabilityID": "CVE-2026-99999", "Severity": "CRITICAL"})
                            _write_json(out_path, {"Results": [{"Vulnerabilities": vulns}]})
                        return argparse.Namespace(returncode=0, stdout="", stderr="")
                    if len(cmd) >= 2 and cmd[1].endswith("trivy_exceptions.py"):
                        if "render" in cmd:
                            out_path = Path(cmd[cmd.index("--output") + 1])
                            out_path.write_text("# empty\n", encoding="utf-8")
                        return argparse.Namespace(returncode=0, stdout="OK", stderr="")
                    if len(cmd) >= 2 and cmd[1].endswith("report_base_digests.py"):
                        _write_json(Path(cmd[cmd.index("--json-out") + 1]), {"imageCount": 31})
                        Path(cmd[cmd.index("--markdown-out") + 1]).write_text("# ok\n", encoding="utf-8")
                        return argparse.Namespace(returncode=0, stdout="", stderr="")
                    return argparse.Namespace(returncode=0, stdout="", stderr="")

                args = argparse.Namespace(
                    version=VERSION,
                    state=state,
                    docker_build=docker_build,
                    output=output,
                    gate_severity="CRITICAL",
                    no_resolve_bases=True,
                    record_state=True,
                )
                with patch.object(docker_supply_chain, "run", side_effect=fake_run):
                    if inject_critical:
                        with self.assertRaisesRegex(RuntimeError, "cedar-infra-nginx"):
                            docker_supply_chain.gate(args)
                    else:
                        docker_supply_chain.gate(args)
                        provenance = json.loads((output / "provenance.json").read_text(encoding="utf-8"))
                        self.assertEqual(docker_supply_chain.IN_TOTO_STATEMENT_TYPE, provenance["_type"])
                        self.assertEqual(
                            docker_supply_chain.SLSA_PROVENANCE_PREDICATE_TYPE,
                            provenance["predicateType"],
                        )
                        self.assertEqual(27, len(provenance["subject"]))
                        self.assertEqual(27, len(provenance["predicate"]["cedarEvidence"]["sboms"]))
                        recorded = json.loads(
                            (state / "docker" / "supply-chain" / f"{VERSION}.json").read_text(encoding="utf-8")
                        )
                        self.assertTrue(recorded["passed"])
                        self.assertEqual(27, recorded["imageCount"])

    def test_sign_signs_all_27_digests_when_oidc_present_and_skips_cleanly_without(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            output = root / "evidence"
            _make_completion(state)

            args = argparse.Namespace(
                version=VERSION,
                state=state,
                output=output,
                dry_run=False,
                require_oidc=False,
                record_state=True,
            )

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ACTIONS_ID_TOKEN_REQUEST_URL", None)
                with patch.object(docker_supply_chain, "run") as run_mock:
                    docker_supply_chain.sign(args)
                run_mock.assert_not_called()
                manifest = json.loads((output / "signing-manifest.json").read_text(encoding="utf-8"))
                self.assertFalse(manifest["signed"])

            with patch.dict(os.environ, {"ACTIONS_ID_TOKEN_REQUEST_URL": "https://oidc.example/token"}):
                with patch.object(docker_supply_chain, "run") as run_mock:
                    docker_supply_chain.sign(args)
                self.assertEqual(27, run_mock.call_count)
                first_cmd = run_mock.call_args_list[0].args[0]
                self.assertEqual(["cosign", "sign", "--yes"], first_cmd[:3])
                self.assertIn("@sha256:", first_cmd[-1])
                recorded = json.loads(
                    (state / "docker" / "signatures" / f"{VERSION}.json").read_text(encoding="utf-8")
                )
                self.assertTrue(recorded["signed"])
                self.assertEqual(27, len(recorded["subjects"]))

    def test_build_train_workflow_wires_supply_chain_gate_provenance_and_signing(self):
        workflow = (
            Path(__file__).resolve().parents[2] / ".github" / "workflows" / "build-train.yml"
        ).read_text(encoding="utf-8")
        verify_job = workflow.split("  verify-docker-train:", 1)[1]
        self.assertIn("id-token: write", verify_job)
        self.assertIn("attestations: write", verify_job)
        self.assertIn("aquasecurity/setup-trivy@", verify_job)
        self.assertIn("sigstore/cosign-installer@", verify_job)
        self.assertIn("actions/attest-build-provenance@", verify_job)
        self.assertIn("docker_supply_chain.py gate", verify_job)
        self.assertIn("docker_supply_chain.py sign", verify_job)
        self.assertIn("docker-supply-chain-evidence", verify_job)
        # Both gate and signing must execute before advancing docker/current.json.
        gate_pos = verify_job.index("docker_supply_chain.py gate")
        sign_pos = verify_job.index("docker_supply_chain.py sign")
        advance_pos = verify_job.index("Advance the completed Docker-train pointer")
        self.assertLess(gate_pos, sign_pos)
        self.assertLess(sign_pos, advance_pos)


if __name__ == "__main__":
    unittest.main()
