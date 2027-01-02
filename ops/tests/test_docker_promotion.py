import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "build"))

import docker_promotion  # noqa: E402
import docker_train  # noqa: E402
import oci_registry  # noqa: E402


TRAIN_1 = "3.0.14-dev.20261229.0448"
TRAIN_2 = "3.0.15-dev.20261229.0835"
TRAIN_3 = "3.0.16-dev.20261230.0100"


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _seed_completed_train(state: Path, train: str, seed_offset: int = 0) -> dict:
    config = docker_train.load_json(docker_train.DEFAULT_CONFIG)
    source = {
        "version": train,
        "repositories": {
            "cedar-development": "1" * 40,
            "cedar-cli": "2" * 40,
            "cedar-docker-build": "3" * 40,
            "cedar-docker-deploy": "4" * 40,
        },
    }
    _write_json(state / "trains" / f"{train}.json", source)
    source_sha = hashlib.sha256((state / "trains" / f"{train}.json").read_bytes()).hexdigest()

    images = []
    for idx, image in enumerate(docker_train.core_images(config), start=1):
        val = seed_offset * 100 + idx
        images.append({
            "image": image,
            "reference": docker_train.reference_for(config, image, train),
            "digest": f"sha256:{val:064x}",
            "platform": "linux/amd64",
            "platforms": ["linux/amd64", "linux/arm64"],
            "manifests": {
                "linux/amd64": f"sha256:{(val + 10000):064x}",
                "linux/arm64": f"sha256:{(val + 20000):064x}",
            },
            "sourceRevision": "3" * 40,
        })
    completion = {
        "schemaVersion": 3,
        "version": train,
        "sourceManifestSha256": source_sha,
        "npmPlanSha256": "a" * 64,
        "frontendManifestSha256": "b" * 64,
        "backendManifestSha256": "c" * 64,
        "images": images,
    }
    _write_json(state / "docker" / "completed" / f"{train}.json", completion)
    _write_json(
        state / "docker" / "supply-chain" / f"{train}.json",
        {
            "schemaVersion": 1,
            "version": train,
            "passed": True,
            "provenanceSha256": "d" * 64,
            "sboms": [{"image": img["image"]} for img in images],
        },
    )
    _write_json(
        state / "docker" / "signatures" / f"{train}.json",
        {"schemaVersion": 1, "version": train, "signed": True, "subjects": []},
    )
    _write_json(
        state / "docker" / "acceptance" / f"{train}.json",
        {"schemaVersion": 1, "version": train, "passed": True},
    )
    return completion


class FakeRegistry:
    """In-memory fake OciRegistryClient storing exact (repo, tag) -> digest mappings."""

    def __init__(self) -> None:
        self.tags: dict[tuple[str, str], str] = {}
        self.digests: set[tuple[str, str]] = set()
        self.deleted: list[tuple[str, str]] = []
        self.copied: list[tuple[str, str, str]] = []

    def copy_image(self, source, destination, *, expected_digest=None, copy_cosign_artifacts=False):
        src = oci_registry.parse_reference(source)
        dst = oci_registry.parse_reference(destination)
        digest = expected_digest or src.digest
        assert digest is not None
        self.tags[(dst.name, dst.tag)] = digest
        self.digests.add((dst.name, digest))
        self.copied.append((src.reference, dst.reference, digest))
        return {
            "source": src.reference,
            "destination": dst.reference,
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "digest": digest,
            "platforms": {"linux/amd64": digest, "linux/arm64": digest},
            "cosignArtifacts": [f"sha256-{digest.split(':')[1]}.sig"] if copy_cosign_artifacts else [],
        }

    def head_manifest_digest(self, ref):
        if ref.digest:
            return ref.digest if (ref.name, ref.digest) in self.digests else None
        return self.tags.get((ref.name, ref.tag))

    def delete_manifest(self, ref):
        assert ref.digest is not None
        key = (ref.name, ref.digest)
        self.deleted.append(key)
        existed = key in self.digests
        self.digests.discard(key)
        for tag_key, tag_digest in list(self.tags.items()):
            if tag_key[0] == ref.name and tag_digest == ref.digest:
                del self.tags[tag_key]
        return existed


class DockerPromotionTest(unittest.TestCase):
    def test_platform_and_resource_declarations_in_docker_train_config(self):
        cfg = docker_train.load_json(docker_train.DEFAULT_CONFIG)
        self.assertEqual(["linux/amd64", "linux/arm64"], cfg["platforms"])
        reqs = cfg["requirements"]
        self.assertEqual("4.93.0", reqs["minimumDockerDesktopMacOS"])
        self.assertEqual("5.3.0", reqs["knownGoodDockerCompose"])
        self.assertEqual("7.0.14", reqs["minimumLinuxKernelMacOSVM"])
        res = cfg["measuredResources"]
        self.assertEqual(7.4, res["backend18Containers"]["compressedTransferGB"])
        self.assertEqual(19.1, res["backend18Containers"]["unpackedDiskGB"])
        self.assertEqual(11.3, res["backend18Containers"]["idleRamGiB"])
        self.assertEqual(8, res["recommendedCiRunner"]["vcpus"])
        self.assertEqual(32, res["recommendedCiRunner"]["ramGiB"])
        self.assertEqual(300, res["recommendedCiRunner"]["ssdGB"])

        # Cross-check Docker Desktop minimum against cedar-cli toolchain.json when present.
        toolchain = Path(__file__).resolve().parents[3] / "cedar-cli/org/metadatacenter/release_support/toolchain.json"
        if toolchain.is_file():
            tc = json.loads(toolchain.read_text(encoding="utf-8"))
            self.assertEqual(tc["docker"]["minimumDesktop"], reqs["minimumDockerDesktopMacOS"])

    def test_parse_reference_handles_docker_hub_loopback_and_nexus(self):
        hub = oci_registry.parse_reference("metadatacenter/cedar-infra-nginx:3.0.15")
        self.assertEqual(("docker.io", "metadatacenter/cedar-infra-nginx", "3.0.15", None),
                         (hub.registry, hub.repository, hub.tag, hub.digest))
        self.assertEqual("registry-1.docker.io", hub.api_host)
        self.assertEqual("https", hub.scheme)

        local = oci_registry.parse_reference("127.0.0.1:5050/dev/cedar-infra-nginx@sha256:" + "a" * 64)
        self.assertEqual("127.0.0.1:5050", local.registry)
        self.assertEqual("dev/cedar-infra-nginx", local.repository)
        self.assertEqual("http", local.scheme)

        nexus = oci_registry.parse_reference("nexus.bmir.stanford.edu/docker-cedar-releases/cedar-server-user:3.0.15")
        self.assertEqual("nexus.bmir.stanford.edu", nexus.registry)
        self.assertEqual("docker-cedar-releases/cedar-server-user", nexus.repository)
        self.assertEqual("https", nexus.scheme)

    def test_validate_release_rejects_dev_train_tags(self):
        self.assertEqual("3.0.15", docker_promotion.validate_release("3.0.15"))
        self.assertEqual("3.0.15-rc.1", docker_promotion.validate_release("3.0.15-rc.1"))
        with self.assertRaises(ValueError):
            docker_promotion.validate_release("3.0.15-dev.20261229.0835")

    def test_promote_release_copies_25_runtime_images_without_rebuilding_and_records_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            _seed_completed_train(state, TRAIN_1, seed_offset=1)
            fake = FakeRegistry()

            args = argparse.Namespace(
                config=docker_promotion.DEFAULT_CONFIG,
                policy=docker_promotion.DEFAULT_POLICY,
                train=TRAIN_1,
                release="3.0.14",
                state=state,
                compose_commit="5" * 40,
                routing_ref="release/3.0.14",
                include_internal_bases=False,
                copy_cosign=True,
                workers=2,
                dry_run=False,
                output=None,
            )
            with patch.object(docker_promotion, "OciRegistryClient", return_value=fake):
                manifest = docker_promotion.promote_release(args)

            self.assertEqual(25, len(manifest["images"]))
            self.assertEqual(25, len(fake.copied))
            self.assertEqual("5" * 40, manifest["composeConfig"]["commit"])
            self.assertEqual("release/3.0.14", manifest["composeConfig"]["routingRef"])
            self.assertEqual("d" * 64, manifest["evidence"]["provenanceSha256"])
            self.assertTrue(manifest["evidence"]["signed"])
            self.assertEqual(f"docker/acceptance/{TRAIN_1}.json", manifest["evidence"]["acceptance"])
            recorded = json.loads((state / "docker/releases/3.0.14.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["images"], recorded["images"])
            # Immutability: refusing to re-record the same release tag with a different train.
            _seed_completed_train(state, TRAIN_2, seed_offset=2)
            args.train = TRAIN_2
            with patch.object(docker_promotion, "OciRegistryClient", return_value=fake):
                with self.assertRaisesRegex(RuntimeError, "immutable"):
                    docker_promotion.promote_release(args)

    def test_atomic_env_promotion_stage_order_rollback_and_bounded_retention(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            env_dir = root / "envs"
            fake = FakeRegistry()

            # Promote 3 distinct releases (3.0.14, 3.0.15, 3.0.16).
            for rel, train, offset in (
                ("3.0.14", TRAIN_1, 1),
                ("3.0.15", TRAIN_2, 2),
                ("3.0.16", TRAIN_3, 3),
            ):
                _seed_completed_train(state, train, seed_offset=offset)
                with patch.object(docker_promotion, "OciRegistryClient", return_value=fake):
                    docker_promotion.promote_release(argparse.Namespace(
                        config=docker_promotion.DEFAULT_CONFIG,
                        policy=docker_promotion.DEFAULT_POLICY,
                        train=train,
                        release=rel,
                        state=state,
                        compose_commit=f"{offset}" * 40,
                        routing_ref=f"release/{rel}",
                        include_internal_bases=False,
                        copy_cosign=False,
                        workers=2,
                        dry_run=False,
                        output=None,
                    ))

            def deploy(env: str, rel: str):
                with patch.object(docker_promotion, "OciRegistryClient", return_value=fake):
                    return docker_promotion.deploy_env(argparse.Namespace(
                        config=docker_promotion.DEFAULT_CONFIG,
                        policy=docker_promotion.DEFAULT_POLICY,
                        env=env,
                        release=rel,
                        state=state,
                        env_dir=env_dir,
                        allow_skip_stage=False,
                        skip_registry_verify=False,
                        workers=2,
                    ))

            # Cannot promote straight to staging before development.
            with self.assertRaisesRegex(RuntimeError, "not been promoted to development"):
                deploy("staging", "3.0.14")

            # Promote 3.0.14 all the way: development -> staging -> production.
            deploy("development", "3.0.14")
            deploy("staging", "3.0.14")
            deploy("production", "3.0.14")

            # Promote 3.0.15 all the way, and 3.0.16 to development only.
            deploy("development", "3.0.15")
            deploy("staging", "3.0.15")
            deploy("production", "3.0.15")
            deploy("development", "3.0.16")

            # Verify atomic .env contains pinned digests and compose config.
            prod_env = (env_dir / "production" / "cedar-release.env").read_text(encoding="utf-8")
            self.assertIn("CEDAR_RELEASE_VERSION=3.0.15", prod_env)
            self.assertIn("CEDAR_COMPOSE_COMMIT=" + "2" * 40, prod_env)
            self.assertIn("CEDAR_IMAGE_DIGEST_CEDAR_INFRA_NGINX=sha256:", prod_env)

            # Deterministic rollback of production from 3.0.15 -> 3.0.14 (auto-selected from history).
            with patch.object(docker_promotion, "OciRegistryClient", return_value=fake):
                rb = docker_promotion.rollback_env(argparse.Namespace(
                    config=docker_promotion.DEFAULT_CONFIG,
                    policy=docker_promotion.DEFAULT_POLICY,
                    env="production",
                    to_release=None,
                    state=state,
                    env_dir=env_dir,
                    reason="regression detected in staging check",
                    skip_registry_verify=False,
                    workers=2,
                ))
            self.assertEqual("rollback", rb["action"])
            self.assertEqual("3.0.14", rb["release"])
            self.assertEqual("3.0.15", rb["previousRelease"])
            self.assertEqual("1" * 40, rb["composeConfig"]["commit"])
            prod_env_after = (env_dir / "production" / "cedar-release.env").read_text(encoding="utf-8")
            self.assertIn("CEDAR_RELEASE_VERSION=3.0.14", prod_env_after)

            # Now active environments pin:
            #   development -> 3.0.16
            #   staging     -> 3.0.15
            #   production  -> 3.0.14 (oldest!)
            # Retention with keep=1 MUST keep 3.0.16 (newest) AND protect 3.0.15 (staging) AND 3.0.14 (production)!
            plan = docker_promotion.evaluate_retention(state, env_dir, keep_newest=1)
            self.assertEqual(["3.0.16"], plan["keepByRecency"])
            self.assertEqual([], plan["prunedReleases"])
            self.assertEqual(["production"], plan["protectedByEnvironment"]["3.0.14"])
            self.assertEqual(["staging"], plan["protectedByEnvironment"]["3.0.15"])
            self.assertEqual(["development"], plan["protectedByEnvironment"]["3.0.16"])

            # Move staging & production forward to 3.0.16 so 3.0.14 and 3.0.15 are no longer active.
            deploy("staging", "3.0.16")
            deploy("production", "3.0.16")
            with patch.object(docker_promotion, "OciRegistryClient", return_value=fake):
                pruned = docker_promotion.prune_retention(argparse.Namespace(
                    config=docker_promotion.DEFAULT_CONFIG,
                    policy=docker_promotion.DEFAULT_POLICY,
                    state=state,
                    env_dir=env_dir,
                    keep=2,
                    execute=True,
                    output=root / "retention-plan.json",
                ))
            self.assertEqual(["3.0.16", "3.0.15"], pruned["keptReleases"])
            self.assertEqual(["3.0.14"], pruned["prunedReleases"])
            self.assertEqual(25, len(pruned["deletedManifests"]))
            self.assertTrue((state / "docker/releases/pruned/3.0.14.json").is_file())
            self.assertFalse((state / "docker/releases/3.0.14.json").exists())

    def test_retention_never_deletes_digest_shared_with_kept_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            env_dir = Path(tmp) / "envs"
            shared_digest = "sha256:" + "9" * 64
            unique_digest = "sha256:" + "8" * 64
            _write_json(state / "docker/releases/3.0.14.json", {
                "release": "3.0.14",
                "promotedAt": "2026-12-28T00:00:00+00:00",
                "images": [
                    {"image": "cedar-infra-nginx", "reference": "r/cedar-infra-nginx:3.0.14",
                     "pinnedReference": f"r/cedar-infra-nginx@{shared_digest}", "digest": shared_digest},
                    {"image": "cedar-server-user", "reference": "r/cedar-server-user:3.0.14",
                     "pinnedReference": f"r/cedar-server-user@{unique_digest}", "digest": unique_digest},
                ],
            })
            _write_json(state / "docker/releases/3.0.15.json", {
                "release": "3.0.15",
                "promotedAt": "2026-12-29T00:00:00+00:00",
                "images": [
                    {"image": "cedar-infra-nginx", "reference": "r/cedar-infra-nginx:3.0.15",
                     "pinnedReference": f"r/cedar-infra-nginx@{shared_digest}", "digest": shared_digest},
                ],
            })
            plan = docker_promotion.evaluate_retention(state, env_dir, keep_newest=1)
            self.assertEqual(["3.0.14"], plan["prunedReleases"])
            self.assertEqual(["cedar-server-user"], [d["image"] for d in plan["deleteManifests"]])
            self.assertEqual(["cedar-infra-nginx"], [s["image"] for s in plan["skippedSharedDigests"]])

    def test_cli_parser_builds_cleanly(self):
        parser = docker_promotion.build_parser()
        parsed = parser.parse_args(["prune-retention", "--state", "/tmp/state", "--env-dir", "/tmp/envs"])
        self.assertEqual("prune-retention", parsed.command)

    def test_docker_promote_workflow_wires_all_four_actions(self):
        wf = (Path(__file__).resolve().parents[2] / ".github/workflows/docker-promote.yml").read_text(encoding="utf-8")
        for token in (
            "promote-release",
            "deploy-env",
            "rollback-env",
            "prune-retention",
            "docker_promotion.py",
            "push_train_state.py",
        ):
            self.assertIn(token, wf)


if __name__ == "__main__":
    unittest.main()
