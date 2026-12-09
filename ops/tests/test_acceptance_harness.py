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
            cmd = acceptance_harness.docker_run_command(
                image="nexus.example/cedar-acceptance-harness:v1.64.1-abcdef012345",
                cedar_home=cedar_home,
                command=["bash", "-c", "echo ok"],
                env={"GITHUB_WORKSPACE": str(ws), "RUNNER_TEMP": str(runner_temp), "CEDAR_HOME": str(cedar_home)},
                socket_path=root / "missing.sock",
                hosts_path=root / "missing.hosts",
                uid=1001,
                gid=127,
                socket_gid=999,
                interactive=True,
            )
            self.assertIn("-i", cmd)
            self.assertIn("--network", cmd)
            self.assertIn("--ipc=host", cmd)
            self.assertIn("1001:127", cmd)
            self.assertIn("999", cmd)
            mounts = [cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "-v"]
            self.assertEqual(
                sorted([f"{ws.resolve()}:{ws.resolve()}", f"{runner_temp.resolve()}:{runner_temp.resolve()}"]),
                sorted(mounts),
            )


if __name__ == "__main__":
    unittest.main()
