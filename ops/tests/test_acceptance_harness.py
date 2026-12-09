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
            df.write_text("FROM mcr.microsoft.com/playwright:v1.64.1-noble\n", encoding="utf-8")
            req.write_text("PyYAML >= 6.0\n", encoding="utf-8")
            pkg.write_text('{"name":"e2e"}\n', encoding="utf-8")
            lock.write_text('{"lockfileVersion":3}\n', encoding="utf-8")
            tag1 = acceptance_harness.compute_tag(df, req, pkg, lock)
            self.assertRegex(tag1, r"^v1\.64\.1-[0-9a-f]{12}$")
            self.assertEqual(tag1, acceptance_harness.compute_tag(df, req, pkg, lock))
            lock.write_text('{"lockfileVersion":3,"x":1}\n', encoding="utf-8")
            self.assertNotEqual(tag1, acceptance_harness.compute_tag(df, req, pkg, lock))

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


if __name__ == "__main__":
    unittest.main()
