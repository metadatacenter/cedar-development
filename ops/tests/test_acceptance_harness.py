import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "build"))

import tempfile
import unittest

import acceptance_harness


class AcceptanceHarnessTest(unittest.TestCase):
    def test_compute_tag_tracks_every_input_deterministically(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            df = root / "Dockerfile"
            req = root / "requirements.txt"
            pkg = root / "package.json"
            lock = root / "package-lock.json"
            fuzz = root / "schemathesis-requirements.txt"
            df.write_text("FROM mcr.microsoft.com/playwright:v1.64.1-noble\n", encoding="utf-8")
            req.write_text("PyYAML >= 6.0\n", encoding="utf-8")
            pkg.write_text('{"name":"e2e"}\n', encoding="utf-8")
            lock.write_text('{"lockfileVersion":3}\n', encoding="utf-8")
            fuzz.write_text("schemathesis==4.35.3\n", encoding="utf-8")
            tag1 = acceptance_harness.compute_tag(df, req, pkg, lock, fuzz)
            self.assertRegex(tag1, r"^v1\.64\.1-[0-9a-f]{12}$")
            self.assertEqual(tag1, acceptance_harness.compute_tag(df, req, pkg, lock, fuzz))
            lock.write_text('{"lockfileVersion":3,"x":1}\n', encoding="utf-8")
            tag2 = acceptance_harness.compute_tag(df, req, pkg, lock, fuzz)
            self.assertNotEqual(tag1, tag2)
            fuzz.write_text("schemathesis==4.36.0\n", encoding="utf-8")
            self.assertNotEqual(tag2, acceptance_harness.compute_tag(df, req, pkg, lock, fuzz))

    def test_the_image_installs_only_the_pinned_schemathesis_closure(self):
        import re
        build = Path(__file__).resolve().parents[1] / "build"
        dockerfile = (build / "acceptance-harness.Dockerfile").read_text(encoding="utf-8")
        install = re.search(r"schemathesis-venv/bin/pip install ([^&]*)", dockerfile)
        self.assertIsNotNone(install)
        self.assertIn("--require-hashes", install.group(1))
        self.assertIn("-r /opt/cedar-harness/schemathesis-requirements.txt", install.group(1))
        lock = (build / acceptance_harness.SCHEMATHESIS_LOCK).read_text(encoding="utf-8")
        requirements = re.findall(r"^([A-Za-z0-9._-]+)==([^ \\\n]+)", lock, re.MULTILINE)
        self.assertIn("schemathesis", dict(requirements))
        for name, _version in requirements:
            block = lock.split(f"\n{name}==", 1)[1].split("\n    # via", 1)[0]
            self.assertIn("--hash=sha256:", block, name)
        # Every input the image is built from moves the tag, the lock included.
        files = acceptance_harness.input_paths(Path("/home"), build / "acceptance-harness.Dockerfile")
        self.assertEqual(build / acceptance_harness.SCHEMATHESIS_LOCK, files[-1])

    def test_the_image_rebuilds_when_its_schemathesis_lock_changes(self):
        workflow = (Path(__file__).resolve().parents[2] / ".github" / "workflows"
                    / "acceptance-harness-image.yml").read_text(encoding="utf-8")
        self.assertIn("- ops/build/schemathesis-requirements.txt", workflow)

    def test_repo_dockerfile_matches_e2e_playwright_version(self):
        import json
        ops = Path(__file__).resolve().parents[1]
        df = ops / "build" / "acceptance-harness.Dockerfile"
        lock = json.loads((ops / "e2e" / "package-lock.json").read_text(encoding="utf-8"))
        pw = lock["packages"]["node_modules/playwright"]["version"]
        self.assertEqual(f"v{pw}", acceptance_harness.base_playwright_version(df))

    def test_docker_run_command_deduplicates_nested_mounts_and_forwards_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            cedar_home = ws / "CEDAR"
            runner_temp = root / "tmp"
            cedar_home.mkdir(parents=True)
            runner_temp.mkdir(parents=True)
            env = {
                "GITHUB_ACTIONS": "true",
                "RUNNER_ENVIRONMENT": "github-hosted",
                "GITHUB_WORKSPACE": str(ws),
                "GITHUB_RUN_ID": "12345",
                "GITHUB_ENV": str(runner_temp / "gh-env"),
                "CEDAR_PERF_MONITOR_LOGIN": "monitor@test.com",
                "CEDAR_PERF_MONITOR_PASSWORD": "secret",
                "RUNNER_TEMP": str(runner_temp),
                "CEDAR_HOME": str(cedar_home),
            }
            cmd = acceptance_harness.docker_run_command(
                image="nexus.example/cedar-acceptance-harness:v1.64.1-abcdef012345",
                cedar_home=cedar_home,
                command=["bash", "-c", "echo ok"],
                env=env,
                socket_path=root / "missing.sock",
                hosts_path=root / "missing.hosts",
                uid=1001,
                gid=127,
                socket_gid=999,
                interactive=True,
            )
            self.assertIn("-i", cmd)
            self.assertIn("--label", cmd)
            self.assertIn("cedar.acceptance.harness=1", cmd)
            self.assertIn("--network", cmd)
            self.assertIn("--ipc=host", cmd)
            self.assertIn("1001:127", cmd)
            self.assertIn("999", cmd)
            forwarded = [cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "-e"]
            for key in (
                "GITHUB_ACTIONS",
                "RUNNER_ENVIRONMENT",
                "GITHUB_RUN_ID",
                "GITHUB_ENV",
                "CEDAR_PERF_MONITOR_LOGIN",
                "CEDAR_PERF_MONITOR_PASSWORD",
            ):
                self.assertIn(key, forwarded)
            mounts = [cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "-v"]
            self.assertEqual(
                sorted([f"{ws.resolve()}:{ws.resolve()}", f"{runner_temp.resolve()}:{runner_temp.resolve()}"]),
                sorted(mounts),
            )

    def test_link_harness_envs_symlinks_and_ages_e2e_lockfile(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cli_dir = home / "cedar-cli"
            e2e_dir = home / "cedar-development" / "ops" / "e2e"
            cli_dir.mkdir(parents=True)
            e2e_dir.mkdir(parents=True)
            lock = e2e_dir / "package-lock.json"
            lock.write_text('{"lockfileVersion":3}\n', encoding="utf-8")

            acceptance_harness.link_harness_envs(home)

            self.assertEqual(str((cli_dir / ".venv").readlink()), "/opt/cedar-harness/cli-venv")
            self.assertEqual(str((e2e_dir / "node_modules").readlink()), "/opt/cedar-harness/e2e/node_modules")
            self.assertEqual(int(lock.stat().st_mtime), 1)

    def test_publish_only_ensure_skips_pull_and_build_when_remote_manifest_exists(self):
        import argparse
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "cedar-cli").mkdir(parents=True)
            (home / "cedar-cli" / "requirements.txt").write_text("PyYAML >= 6.0\n", encoding="utf-8")
            e2e = home / "cedar-development" / "ops" / "e2e"
            e2e.mkdir(parents=True)
            (e2e / "package.json").write_text('{"name":"e2e"}\n', encoding="utf-8")
            (e2e / "package-lock.json").write_text('{"lockfileVersion":3}\n', encoding="utf-8")
            df = home / "Dockerfile"
            df.write_text("FROM mcr.microsoft.com/playwright:v1.64.1-noble\n", encoding="utf-8")
            (home / "schemathesis-requirements.txt").write_text("schemathesis==4.35.3\n", encoding="utf-8")
            args = argparse.Namespace(
                cedar_home=home,
                dockerfile=df,
                prefix="ghcr.io/metadatacenter",
                fallback_prefix="nexus.bmir.stanford.edu/docker-cedar-internal",
                mirror_prefix="",
                push=True,
                publish_only=True,
                link=False,
                output_env=None,
            )
            with patch.object(acceptance_harness, "remote_manifest_exists", return_value=True) as manifest_mock, \
                 patch.object(acceptance_harness, "build_image") as build_mock, \
                 patch.object(acceptance_harness, "_docker_transfer") as transfer_mock:
                code = acceptance_harness.cmd_ensure(args)
            self.assertEqual(0, code)
            manifest_mock.assert_called_once()
            build_mock.assert_not_called()
            transfer_mock.assert_not_called()

    def test_runtime_ensure_falls_back_from_ghcr_to_nexus_when_needed(self):
        import argparse
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "cedar-cli").mkdir(parents=True)
            (home / "cedar-cli" / "requirements.txt").write_text("PyYAML >= 6.0\n", encoding="utf-8")
            e2e = home / "cedar-development" / "ops" / "e2e"
            e2e.mkdir(parents=True)
            (e2e / "package.json").write_text('{"name":"e2e"}\n', encoding="utf-8")
            (e2e / "package-lock.json").write_text('{"lockfileVersion":3}\n', encoding="utf-8")
            df = home / "Dockerfile"
            df.write_text("FROM mcr.microsoft.com/playwright:v1.64.1-noble\n", encoding="utf-8")
            (home / "schemathesis-requirements.txt").write_text("schemathesis==4.35.3\n", encoding="utf-8")
            tag = acceptance_harness.compute_tag(df, home / "cedar-cli/requirements.txt", e2e / "package.json",
                                                 e2e / "package-lock.json", home / "schemathesis-requirements.txt")
            ghcr_ref = f"ghcr.io/metadatacenter/cedar-acceptance-harness:{tag}"
            nexus_ref = f"nexus.bmir.stanford.edu/docker-cedar-internal/cedar-acceptance-harness:{tag}"
            env_out = home / "github.env"
            args = argparse.Namespace(
                cedar_home=home,
                dockerfile=df,
                prefix="ghcr.io/metadatacenter",
                fallback_prefix="nexus.bmir.stanford.edu/docker-cedar-internal",
                mirror_prefix="",
                push=False,
                publish_only=False,
                link=False,
                output_env=env_out,
            )
            with patch.object(acceptance_harness, "docker_exists", return_value=False), \
                 patch.object(acceptance_harness, "remote_manifest_exists", side_effect=lambda r: r == nexus_ref), \
                 patch.object(acceptance_harness, "_docker_transfer", return_value=True) as transfer_mock, \
                 patch.object(acceptance_harness.subprocess, "run") as run_mock:
                code = acceptance_harness.cmd_ensure(args)
            self.assertEqual(0, code)
            transfer_mock.assert_called_once_with("pull", nexus_ref)
            run_mock.assert_called_once_with(["docker", "tag", nexus_ref, ghcr_ref], check=True)
            self.assertEqual(f"CEDAR_ACCEPTANCE_HARNESS_IMAGE={ghcr_ref}\n", env_out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
