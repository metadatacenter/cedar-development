import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "build"))

import docker_hub_publish  # noqa: E402
import docker_promotion  # noqa: E402
import docker_train  # noqa: E402
import oci_registry  # noqa: E402


TRAIN = "3.0.15-dev.20261229.0835"
RELEASE = "3.0.15"


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _make_release_manifest(state: Path, *, include_evidence: bool = True, include_internal: bool = False) -> dict:
    config = docker_train.load_json(docker_train.DEFAULT_CONFIG)
    selected = list(docker_promotion.runtime_images(config))
    if include_internal:
        selected = docker_promotion.internal_base_images(config) + selected
    images = []
    for idx, image in enumerate(selected, start=1):
        digest = f"sha256:{idx:064x}"
        prefix = "nexus.bmir.stanford.edu/docker-cedar-releases"
        images.append({
            "image": image,
            "reference": f"{prefix}/{image}:{RELEASE}",
            "pinnedReference": f"{prefix}/{image}@{digest}",
            "digest": digest,
            "platform": "linux/amd64",
            "platforms": ["linux/amd64", "linux/arm64"],
        })
    evidence = {
        "completion": f"docker/completed/{TRAIN}.json",
        "supplyChain": f"docker/supply-chain/{TRAIN}.json",
        "provenanceSha256": "d" * 64,
        "signatures": f"docker/signatures/{TRAIN}.json",
        "signed": True,
        "acceptance": f"docker/acceptance/{TRAIN}.json",
    }
    if not include_evidence:
        del evidence["acceptance"]
    manifest = {
        "schemaVersion": 1,
        "release": RELEASE,
        "train": TRAIN,
        "promotedAt": "2026-12-29T10:00:00+00:00",
        "sourceManifestSha256": "a" * 64,
        "composeConfig": {"commit": "4" * 40, "routingRef": f"release/{RELEASE}"},
        "evidence": evidence,
        "sourcePrefix": "nexus.bmir.stanford.edu/docker-cedar",
        "destPrefix": "nexus.bmir.stanford.edu/docker-cedar-releases",
        "images": images,
    }
    _write_json(state / "docker/releases" / f"{RELEASE}.json", manifest)
    return manifest


class FakeHubRegistry:
    def __init__(self) -> None:
        self.tags: dict[tuple[str, str], str] = {}
        self.copied: list[tuple[str, str]] = []

    def copy_image(self, source, destination, *, expected_digest=None, copy_cosign_artifacts=False):
        src = oci_registry.parse_reference(source)
        dst = oci_registry.parse_reference(destination)
        digest = expected_digest or src.digest
        assert digest is not None
        self.tags[(dst.name, dst.tag)] = digest
        self.copied.append((src.reference, dst.reference))
        return {
            "source": src.reference,
            "destination": dst.reference,
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "digest": digest,
            "platforms": {"linux/amd64": digest, "linux/arm64": digest},
            "cosignArtifacts": [f"sha256-{digest.split(':')[1]}.sig"] if copy_cosign_artifacts else [],
        }

    def head_manifest_digest(self, ref):
        return self.tags.get((ref.name, ref.tag))


class DockerHubPublishTest(unittest.TestCase):
    def test_public_inventory_policy_matches_25_runtime_images_and_excludes_internal_and_admin(self):
        config = docker_train.load_json(docker_hub_publish.DEFAULT_CONFIG)
        policy = docker_train.load_json(docker_hub_publish.DEFAULT_POLICY)
        public = docker_hub_publish.public_runtime_images(config, policy)
        self.assertEqual(25, len(public))
        self.assertNotIn("cedar-java", public)
        self.assertNotIn("cedar-microservice", public)
        for admin in policy["publicInventory"]["optionalAdminImages"]:
            self.assertNotIn(admin, public)
        descriptions = policy["publicInventory"]["repositoryDescriptions"]
        self.assertEqual(set(public), set(descriptions.keys()))
        for img, desc in descriptions.items():
            self.assertTrue(desc.strip(), f"empty description for {img}")

    def test_publish_copies_only_25_public_images_and_advances_latest_after_full_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            _make_release_manifest(state, include_evidence=True, include_internal=True)
            fake = FakeHubRegistry()

            with patch.object(docker_hub_publish, "OciRegistryClient", return_value=fake):
                receipt = docker_hub_publish.publish(argparse.Namespace(
                    config=docker_hub_publish.DEFAULT_CONFIG,
                    policy=docker_hub_publish.DEFAULT_POLICY,
                    release=RELEASE,
                    state=state,
                    source_prefix=None,
                    target_prefix="metadatacenter",
                    update_latest=True,
                    copy_cosign=True,
                    allow_missing_evidence=False,
                    workers=2,
                    output=Path(tmp) / "receipt.json",
                ))

            self.assertEqual(25, receipt["imageCount"])
            self.assertTrue(receipt["latestUpdated"])
            self.assertTrue(receipt["versionedVerification"]["passed"])
            self.assertTrue(receipt["latestVerification"]["passed"])
            # 25 versioned copies + 25 :latest copies = 50; zero internal bases!
            self.assertEqual(50, len(fake.copied))
            self.assertFalse(any("cedar-java" in dst or "cedar-microservice" in dst for _, dst in fake.copied))
            self.assertTrue((state / f"docker/docker-hub/{RELEASE}.json").is_file())

    def test_latest_gate_refuses_when_single_image_missing_or_mismatched_or_evidence_incomplete(self):
        config = docker_train.load_json(docker_hub_publish.DEFAULT_CONFIG)
        policy = docker_train.load_json(docker_hub_publish.DEFAULT_POLICY)

        # Case 1: One image missing in target registry -> :latest MUST NOT move.
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            manifest = _make_release_manifest(state, include_evidence=True)
            fake = FakeHubRegistry()
            for entry in manifest["images"][:-1]:  # omit 1 image!
                ref = oci_registry.parse_reference(f"metadatacenter/{entry['image']}:{RELEASE}")
                fake.tags[(ref.name, ref.tag)] = entry["digest"]

            with patch.object(docker_hub_publish, "OciRegistryClient", return_value=fake):
                with self.assertRaisesRegex(RuntimeError, "Refusing to move :latest.*24/25"):
                    docker_hub_publish.update_latest(argparse.Namespace(
                        config=docker_hub_publish.DEFAULT_CONFIG,
                        policy=docker_hub_publish.DEFAULT_POLICY,
                        release=RELEASE,
                        state=state,
                        target_prefix="metadatacenter",
                        allow_missing_evidence=False,
                        workers=2,
                    ))
            self.assertFalse(any(tag == "latest" for _, tag in fake.tags))

        # Case 2: All 25 present, but 1 image has a mismatched digest -> :latest MUST NOT move.
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            manifest = _make_release_manifest(state, include_evidence=True)
            fake = FakeHubRegistry()
            for entry in manifest["images"]:
                ref = oci_registry.parse_reference(f"metadatacenter/{entry['image']}:{RELEASE}")
                digest = "sha256:" + "f" * 64 if entry["image"] == "cedar-infra-nginx" else entry["digest"]
                fake.tags[(ref.name, ref.tag)] = digest

            with patch.object(docker_hub_publish, "OciRegistryClient", return_value=fake):
                with self.assertRaisesRegex(RuntimeError, "digest mismatch.*cedar-infra-nginx"):
                    docker_hub_publish.update_latest(argparse.Namespace(
                        config=docker_hub_publish.DEFAULT_CONFIG,
                        policy=docker_hub_publish.DEFAULT_POLICY,
                        release=RELEASE,
                        state=state,
                        target_prefix="metadatacenter",
                        allow_missing_evidence=False,
                        workers=2,
                    ))
            self.assertFalse(any(tag == "latest" for _, tag in fake.tags))

        # Case 3: Missing acceptance evidence -> publish refuses outright.
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            _make_release_manifest(state, include_evidence=False)
            fake = FakeHubRegistry()
            with patch.object(docker_hub_publish, "OciRegistryClient", return_value=fake):
                with self.assertRaisesRegex(RuntimeError, "without complete release evidence.*acceptance"):
                    docker_hub_publish.publish(argparse.Namespace(
                        config=docker_hub_publish.DEFAULT_CONFIG,
                        policy=docker_hub_publish.DEFAULT_POLICY,
                        release=RELEASE,
                        state=state,
                        source_prefix=None,
                        target_prefix="metadatacenter",
                        update_latest=True,
                        copy_cosign=False,
                        allow_missing_evidence=False,
                        workers=2,
                        output=None,
                    ))
            self.assertEqual([], fake.copied)

    def test_verify_anonymous_pull_uses_isolated_empty_docker_config_and_verifies_digests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            manifest = _make_release_manifest(state, include_evidence=True)
            by_image = {e["image"]: e["digest"] for e in manifest["images"]}
            observed_docker_configs: list[dict] = []

            def fake_run(cmd, *, env, cwd=None, timeout=600):
                cfg_path = Path(env["DOCKER_CONFIG"]) / "config.json"
                observed_docker_configs.append(json.loads(cfg_path.read_text(encoding="utf-8")))
                self.assertNotIn("DOCKERHUB_TOKEN", env)
                self.assertNotIn("BMIR_NEXUS_PASSWORD", env)
                if cmd[:2] == ["docker", "pull"]:
                    return argparse.Namespace(returncode=0, stdout="", stderr="")
                if cmd[:3] == ["docker", "image", "inspect"]:
                    ref = cmd[3]
                    repo = ref.rsplit(":", 1)[0]
                    img = repo.rsplit("/", 1)[1]
                    payload = [{
                        "Os": "linux",
                        "Architecture": "arm64",
                        "RepoDigests": [f"{repo}@{by_image[img]}"],
                    }]
                    return argparse.Namespace(returncode=0, stdout=json.dumps(payload), stderr="")
                if cmd[:2] == ["docker", "run"]:
                    return argparse.Namespace(returncode=0, stdout="nginx version: nginx/1.29", stderr="")
                raise AssertionError(f"unexpected command: {cmd}")

            with patch.object(docker_hub_publish, "_run_docker", side_effect=fake_run):
                report = docker_hub_publish.verify_anonymous_pull(argparse.Namespace(
                    config=docker_hub_publish.DEFAULT_CONFIG,
                    policy=docker_hub_publish.DEFAULT_POLICY,
                    release=RELEASE,
                    state=state,
                    manifest=None,
                    target_prefix="metadatacenter",
                    tag="latest",
                    compose_dir=None,
                    smoke_containers="cedar-infra-nginx",
                    cleanup_pulled=False,
                    workers=2,
                    output=root / "anon-report.json",
                ))

            self.assertTrue(report["anonymousDockerConfig"])
            self.assertTrue(report["allDigestsMatched"])
            self.assertEqual(25, report["imageCount"])
            self.assertEqual(1, len(report["startupChecks"]))
            self.assertTrue(all(cfg == {"auths": {}} for cfg in observed_docker_configs))

    def test_resolve_docker_host_returns_none_when_docker_binary_is_unavailable(self):
        with patch.object(docker_hub_publish.subprocess, "run", side_effect=FileNotFoundError("docker")):
            self.assertIsNone(docker_hub_publish._resolve_docker_host({"PATH": ""}))
        self.assertEqual(
            "unix:///custom/docker.sock",
            docker_hub_publish._resolve_docker_host({"DOCKER_HOST": "unix:///custom/docker.sock"}),
        )

    def test_render_docs_lists_all_25_public_repositories(self):
        md = docker_hub_publish.render_docs(argparse.Namespace(
            config=docker_hub_publish.DEFAULT_CONFIG,
            policy=docker_hub_publish.DEFAULT_POLICY,
            output=None,
        ))
        self.assertIn("metadatacenter/cedar-infra-nginx", md)
        self.assertIn("metadatacenter/cedar-frontend-template-designer", md)
        self.assertIn("cedar-java", md)
        self.assertIn("cedar-admin-tool", md)

    def test_cli_parser_builds_cleanly(self):
        parser = docker_hub_publish.build_parser()
        parsed = parser.parse_args(["update-latest", "--release", RELEASE, "--state", "/tmp/state"])
        self.assertEqual("update-latest", parsed.command)

    def test_docker_hub_publish_workflow_runs_anonymous_pull_in_separate_unauthenticated_job(self):
        wf = (Path(__file__).resolve().parents[2] / ".github/workflows/docker-hub-publish.yml").read_text(encoding="utf-8")
        self.assertIn("publish-docker-hub:", wf)
        self.assertIn("anonymous-pull-verification:", wf)
        anon_job = wf.split("  anonymous-pull-verification:", 1)[1]
        self.assertNotIn("DOCKERHUB_TOKEN", anon_job)
        self.assertNotIn("BMIR_NEXUS_PASSWORD", anon_job)
        self.assertIn("verify-anonymous-pull", anon_job)


if __name__ == "__main__":
    unittest.main()
