import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "runtime/cedar-services.sh"
DEVELOPMENT = Path(__file__).resolve().parents[2]


def a_jdk_reporting(directory, first_line):
    """A JAVA_HOME whose java says what the caller wants it to say."""
    binaries = Path(directory) / "bin"
    binaries.mkdir(parents=True, exist_ok=True)
    java = binaries / "java"
    java.write_text("#!/bin/bash\nprintf '%s\\n' \"$1 is not read\" >/dev/null\n"
                    f"printf '%s\\n' '{first_line}' >&2\n")
    java.chmod(0o755)
    return str(directory)


class NativeProcessSafetyTest(unittest.TestCase):

    # The controller requires a JDK 21, so the suite carries one rather than borrowing whatever the
    # machine happens to have. Without this the tests pass only where a JDK is already installed and
    # exported, which is a CI runner and a developer's own workstation, and nowhere else.
    @classmethod
    def setUpClass(cls):
        cls._java_home = tempfile.TemporaryDirectory()
        cls.java_home = a_jdk_reporting(cls._java_home.name, 'openjdk version "21.0.2" 2024-01-16')

    @classmethod
    def tearDownClass(cls):
        cls._java_home.cleanup()

    def run_library(self, body, **overrides):
        with tempfile.TemporaryDirectory() as temporary:
            cedar_home = Path(temporary)
            # The controller takes the environment its caller already loaded, which is how
            # cedarcli invokes it, so the test supplies one rather than a profile to source.
            environment = {
                **os.environ,
                "CEDAR_HOME": str(cedar_home),
                "CEDAR_DEVELOP_HOME": str(DEVELOPMENT),
                "CEDAR_PROFILE": "develop",
                "CEDAR_VERSION": "2.9.3-SNAPSHOT",
                "CEDAR_SERVICES_LIBRARY_ONLY": "true",
                "JAVA_HOME": self.java_home,
                **overrides,
            }
            return subprocess.run(
                ["bash", "-c", 'source "$1"; eval "$2"', "test", str(SCRIPT), body],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

    def a_jdk_reporting(self, directory, first_line):
        return a_jdk_reporting(directory, first_line)

    def test_a_java_home_with_no_java_in_it_is_refused(self):
        """Only $JAVA_HOME/bin joins PATH, so an unusable one leaves java coming from elsewhere."""
        with tempfile.TemporaryDirectory() as empty:
            result = self.run_library("true", JAVA_HOME=empty)

            self.assertNotEqual(0, result.returncode)
            self.assertIn("has no java to run", result.stderr)
            self.assertIn(empty, result.stderr)

    def test_a_java_home_on_the_wrong_jdk_is_refused_by_version(self):
        with tempfile.TemporaryDirectory() as directory:
            home = self.a_jdk_reporting(directory, 'openjdk version "17.0.9" 2023-10-17')
            result = self.run_library("true", JAVA_HOME=home)

            self.assertNotEqual(0, result.returncode)
            self.assertIn("CEDAR needs JDK 21", result.stderr)
            self.assertIn("reports 17", result.stderr)

    def test_a_java_home_that_reports_no_version_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            home = self.a_jdk_reporting(directory, "not a version at all")
            result = self.run_library("true", JAVA_HOME=home)

            self.assertNotEqual(0, result.returncode)
            self.assertIn("no version this can read", result.stderr)

    def test_a_java_home_on_jdk_21_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            home = self.a_jdk_reporting(directory, 'openjdk version "21.0.2" 2024-01-16')
            result = self.run_library("echo controller loaded", JAVA_HOME=home)

            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("controller loaded", result.stdout)

    def test_the_legacy_jdk_version_spelling_is_read_as_its_major(self):
        """A pre-9 JDK says 1.8.0_202, and reading that as 1 would accept it."""
        with tempfile.TemporaryDirectory() as directory:
            home = self.a_jdk_reporting(directory, 'java version "1.8.0_202"')
            result = self.run_library("true", JAVA_HOME=home)

            self.assertNotEqual(0, result.returncode)
            self.assertIn("reports 8", result.stderr)

    # These say what the controller has to be able to do, not which system it is doing it on, so
    # each runner in the CI matrix supplies a platform and the same assertions cover both. They use
    # the real tools with nothing stubbed, which is the only way a command that is valid on one
    # system and rejected by the other gets caught.

    def test_port_open_sees_a_port_that_is_listening(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            result = self.run_library(f"port_open {port} && echo listening || echo silent")

            self.assertEqual("listening", result.stdout.strip(), result.stderr)

    def test_port_open_sees_a_port_that_is_not(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        # The socket is closed, so nothing holds the port and the answer has to be no.
        result = self.run_library(f"port_open {port} && echo listening || echo silent")

        self.assertEqual("silent", result.stdout.strip(), result.stderr)

    def test_port_owner_names_the_process_holding_the_port(self):
        """What keeps stop from signalling a listener that is not CEDAR, so it has to be right."""
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            result = self.run_library(f"port_owner {port}")

            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(str(os.getpid()), result.stdout.strip())

    def test_file_mtime_reads_the_modification_time_as_a_number(self):
        with tempfile.TemporaryDirectory() as directory:
            written = Path(directory) / "artifact.jar"
            written.write_text("")
            expected = int(written.stat().st_mtime)
            result = self.run_library(f'file_mtime "{written}"')

            self.assertEqual(0, result.returncode, result.stderr)
            self.assertRegex(result.stdout.strip(), r"^\d+$")
            self.assertLessEqual(abs(int(result.stdout.strip()) - expected), 1)

    def test_process_start_epoch_reads_a_live_process_as_a_number(self):
        result = self.run_library("process_start_epoch $$")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertRegex(result.stdout.strip(), r"^\d+$")
        # A shell started moments ago, not the epoch and not the future.
        self.assertLess(abs(int(result.stdout.strip()) - time.time()), 600)

    def test_a_stale_jar_is_recognized_against_the_running_process(self):
        """The whole point of the BINARY column, and it rests on the two readings above agreeing."""
        with tempfile.TemporaryDirectory() as directory:
            jar = Path(directory) / "cedar-group-server-application-2.9.3-SNAPSHOT.jar"
            jar.write_text("")
            os.utime(jar, (time.time() + 3600, time.time() + 3600))
            result = self.run_library(
                f'jar_of() {{ echo "{jar}"; }}; binary_of group $$')

            self.assertEqual("STALE", result.stdout.strip(), result.stderr)

    def test_a_running_service_with_no_jar_for_its_version_is_missing(self):
        """A version change leaves the old process up and no jar for the new version beside it."""
        with tempfile.TemporaryDirectory() as directory:
            absent = Path(directory) / "cedar-group-server-application-2.9.3-SNAPSHOT.jar"
            running = self.run_library(f'jar_of() {{ echo "{absent}"; }}; binary_of group $$')
            stopped = self.run_library(f'jar_of() {{ echo "{absent}"; }}; binary_of group ""')

            self.assertEqual("MISSING", running.stdout.strip(), running.stderr)
            self.assertEqual("-", stopped.stdout.strip(), stopped.stderr)

    def test_restart_starts_every_service_after_a_stop_that_failed(self):
        """One foreign listener made stop fail, and restart then left the whole stack down."""
        with tempfile.TemporaryDirectory() as directory:
            calls = Path(directory) / "calls"
            stub = Path(directory) / "controller"
            stub.write_text('#!/bin/bash\necho "$*" >> "' + str(calls) + '"\n'
                            '[ "$1" = stop ] && exit 1\nexit 0\n')
            stub.chmod(0o755)
            result = self.run_library(
                f'restart_blocker() {{ return 1; }}; SCRIPT_PATH="{stub}"; restart_services group user')

            self.assertEqual(1, result.returncode, result.stderr)
            self.assertEqual(["stop group user", "start group user"],
                             calls.read_text().splitlines())

    @staticmethod
    def _recording_controller(directory):
        """A controller that records each call and succeeds, and the file it records them in."""
        calls = Path(directory) / "calls"
        stub = Path(directory) / "controller"
        stub.write_text('#!/bin/bash\necho "$*" >> "' + str(calls) + '"\nexit 0\n')
        stub.chmod(0o755)
        return stub, calls

    @staticmethod
    def _stale_frontend(root, repository):
        """A frontend checkout whose lockfile moved after its dependencies were installed."""
        checkout = Path(root) / repository
        (checkout / "node_modules").mkdir(parents=True)
        installed = checkout / "node_modules" / ".package-lock.json"
        installed.write_text("{}", encoding="utf-8")
        lock = checkout / "package-lock.json"
        lock.write_text("{}", encoding="utf-8")
        os.utime(installed, (time.time() - 60, time.time() - 60))
        return checkout

    def test_restart_leaves_running_a_service_start_would_refuse(self):
        """A restart stopped a service, and its start then refused it for a reason the stop could not change."""
        with tempfile.TemporaryDirectory() as directory:
            stub, calls = self._recording_controller(directory)
            base = Path(directory) / "cedar-group-server" / "cedar-group-server-application"
            (base / "target").mkdir(parents=True)
            (base / "target" / "cedar-group-server-application-2.9.3-SNAPSHOT.jar").touch()
            (base / "src" / "main" / "resources").mkdir(parents=True)
            (base / "src" / "main" / "resources" / "config.yml").touch()
            result = self.run_library(f'SCRIPT_PATH="{stub}"; restart_services group user',
                                      CEDAR_HOME=directory)

            self.assertEqual(1, result.returncode, result.stderr)
            self.assertEqual(["stop group", "start group"], calls.read_text().splitlines())
            self.assertIn("user: NOT RESTARTED, left running. JAR MISSING", result.stderr)

    def test_restart_leaves_running_a_frontend_whose_lockfile_moved(self):
        with tempfile.TemporaryDirectory() as directory:
            stub, calls = self._recording_controller(directory)
            self._stale_frontend(directory, "cedar-workspace")
            result = self.run_library(f'SCRIPT_PATH="{stub}"; restart_services ui-workspace',
                                      CEDAR_HOME=directory)

            self.assertEqual(1, result.returncode, result.stderr)
            # Nothing is stopped, and stop is not called without names, which would stop every service.
            self.assertFalse(calls.exists())
            self.assertIn("ui-workspace: NOT RESTARTED, left running. node_modules is older",
                          result.stderr)
            self.assertIn("--refresh-dependencies", result.stderr)

    def test_restart_with_a_refresh_restarts_a_frontend_whose_lockfile_moved(self):
        """The start installs the dependencies, so the restart goes ahead."""
        with tempfile.TemporaryDirectory() as directory:
            stub, calls = self._recording_controller(directory)
            self._stale_frontend(directory, "cedar-workspace")
            result = self.run_library(f'SCRIPT_PATH="{stub}"; restart_services ui-workspace',
                                      CEDAR_HOME=directory, CEDAR_REFRESH_STALE_DEPENDENCIES="1")

            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(["stop ui-workspace", "start ui-workspace"],
                             calls.read_text().splitlines())

    @staticmethod
    def _cee_frontend(root, repository, wanted, installed, served=None):
        """A frontend checkout whose lock names one Editor and whose node_modules holds another."""
        checkout = Path(root) / repository
        module = checkout / "node_modules" / "cedar-embeddable-editor"
        served_dir = checkout / "app" / "third_party_components" / "cedar-embeddable-editor"
        module.mkdir(parents=True)
        served_dir.mkdir(parents=True)
        (checkout / "package-lock.json").write_text(json.dumps({
            "packages": {"node_modules/cedar-embeddable-editor": {"version": wanted}},
        }), encoding="utf-8")
        (module / "package.json").write_text(json.dumps({"version": installed}), encoding="utf-8")
        (module / "cedar-embeddable-editor.js").write_text(f"// editor {installed}\n", encoding="utf-8")
        (served_dir / "cedar-embeddable-editor.js").write_text(
            f"// editor {served or installed}\n", encoding="utf-8")

    def test_a_moved_editor_pin_without_a_reinstall_marks_both_frontends_stale(self):
        """The lock moved to a new Editor and npm ci never ran, in the monolith and in Workspace."""
        with tempfile.TemporaryDirectory() as directory:
            self._cee_frontend(directory, "cedar-template-editor", "2.0.6", "2.0.5")
            self._cee_frontend(directory, "cedar-workspace", "2.0.6", "2.0.5")
            result = self.run_library(
                'printf "%s %s %s\n" "$(binary_of ui-main 1)" "$(binary_of ui-workspace 1)" '
                '"$(binary_of ui-designer 1)"',
                CEDAR_HOME=directory,
            )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("STALE STALE -", result.stdout.strip())

    def test_a_reinstalled_editor_that_was_never_copied_is_stale_in_its_own_frontend(self):
        with tempfile.TemporaryDirectory() as directory:
            self._cee_frontend(directory, "cedar-template-editor", "2.0.6", "2.0.6")
            self._cee_frontend(directory, "cedar-workspace", "2.0.6", "2.0.6", served="2.0.5")
            result = self.run_library(
                'printf "%s %s\n" "$(binary_of ui-main 1)" "$(binary_of ui-workspace 1)"',
                CEDAR_HOME=directory,
            )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("current STALE", result.stdout.strip())

    def test_workspace_verifies_host_fonts_bundle_without_standalone_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            self._cee_frontend(directory, "cedar-workspace", "2.0.6", "2.0.6")
            checkout = Path(directory) / "cedar-workspace"
            module = checkout / "node_modules" / "cedar-embeddable-editor"
            served_dir = checkout / "app" / "third_party_components" / "cedar-embeddable-editor"
            (module / "cedar-embeddable-editor.host-fonts.js").write_text("// host-fonts 2.0.6\n", encoding="utf-8")
            (served_dir / "cedar-embeddable-editor.js").unlink()
            (served_dir / "cedar-embeddable-editor.host-fonts.js").write_text("// host-fonts 2.0.6\n", encoding="utf-8")
            current = self.run_library('binary_of ui-workspace 1', CEDAR_HOME=directory)
            (served_dir / "cedar-embeddable-editor.host-fonts.js").write_text("// host-fonts 2.0.5\n", encoding="utf-8")
            stale = self.run_library('binary_of ui-workspace 1', CEDAR_HOME=directory)

        self.assertEqual(0, current.returncode, current.stderr)
        self.assertEqual("current", current.stdout.strip())
        self.assertEqual(0, stale.returncode, stale.stderr)
        self.assertEqual("STALE", stale.stdout.strip())

    def test_only_the_frontends_that_embed_the_editor_are_asked_about_it(self):
        result = self.run_library(
            'for name in ui-main ui-workspace ui-designer ui-openview group; do '
            'if serves_cee "$name"; then printf "%s " "$name"; fi; done; echo')

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("ui-main ui-workspace", result.stdout.strip())

    def test_docker_port_proxy_is_not_a_native_microservice(self):
        result = self.run_library(
            'process_command() { echo "/Applications/Docker.app/Contents/MacOS/com.docker.backend"; }; '
            'process_cwd() { echo "/"; }; '
            'is_service_process group 4242'
        )

        self.assertNotEqual(0, result.returncode)

    def test_process_details_come_from_a_real_platform_process(self):
        """Exercise ps and lsof on both Linux and macOS instead of replacing them."""
        with tempfile.TemporaryDirectory() as directory:
            process = subprocess.Popen(["sleep", "30"], cwd=directory)
            try:
                result = self.run_library(
                    f'printf "command=%s\\ncwd=%s\\n" '
                    f'"$(process_command {process.pid})" "$(process_cwd {process.pid})"'
                )
            finally:
                process.terminate()
                process.wait(timeout=5)

        self.assertEqual(0, result.returncode, result.stderr)
        if "command=\n" in result.stdout and os.environ.get("CODEX_SANDBOX"):
            self.skipTest("the test sandbox does not permit ps process inspection")
        self.assertIn("sleep 30", result.stdout)
        self.assertIn(f"cwd={Path(directory).resolve()}", result.stdout)

    def test_an_older_native_jar_is_still_recognized_for_safe_shutdown(self):
        result = self.run_library(
            'process_command() { echo "java -jar '
            '$CEDAR_HOME/cedar-group-server/cedar-group-server-application/target/'
            'cedar-group-server-application-2.9.2.jar server config.yml"; }; '
            'is_service_process group 4242'
        )

        self.assertEqual(0, result.returncode, result.stderr)

    def test_a_service_running_the_copy_of_its_jar_is_recognized_for_safe_shutdown(self):
        result = self.run_library(
            'process_command() { echo "java -jar $RUN/jars/'
            'cedar-group-server-application-2.9.3-SNAPSHOT.jar server config.yml"; }; '
            'is_service_process group 4242'
        )

        self.assertEqual(0, result.returncode, result.stderr)

    def test_a_service_launches_from_a_copy_of_its_build(self):
        result = self.run_library(
            'mkdir -p "$(dirname "$(jar_of group)")"; printf build > "$(jar_of group)"; '
            'exec() { echo "EXEC $*"; }; '
            'run_one_foreground group'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("-jar ", result.stdout)
        self.assertIn("/log/run/jars/cedar-group-server-application-2.9.3-SNAPSHOT.jar server ",
                      result.stdout)
        self.assertNotIn("/target/", result.stdout)

    def test_a_rebuild_leaves_the_copy_a_service_runs_unchanged(self):
        """A Maven build rewrote the jar in target/ under four running services, which then failed."""
        result = self.run_library(
            'mkdir -p "$(dirname "$(jar_of group)")"; printf first > "$(jar_of group)"; '
            'running=$(stage_running_jar group) || exit 1; '
            # The running process holds its copy open, and the build is rewritten in place.
            'exec 3<"$running"; '
            'printf second > "$(jar_of group)"; '
            'echo "copy=$(cat "$running")"; '
            # A restart copies the new build to the same path without touching the open file.
            'staged=$(stage_running_jar group) || exit 1; '
            'echo "restarted=$(cat "$staged") path=$([ "$staged" = "$running" ] && echo same)"; '
            'echo "held=$(cat <&3)"'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("copy=first", result.stdout)
        self.assertIn("restarted=second path=same", result.stdout)
        self.assertIn("held=first", result.stdout)

    def test_copying_a_build_removes_only_that_service_s_other_versions(self):
        result = self.run_library(
            'mkdir -p "$(dirname "$(jar_of group)")" "$RUN/jars"; printf build > "$(jar_of group)"; '
            'touch "$RUN/jars/cedar-group-server-application-2.9.2.jar" '
            '"$RUN/jars/cedar-user-server-application-2.9.2.jar"; '
            'stage_running_jar group >/dev/null || exit 1; '
            'ls "$RUN/jars"'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["cedar-group-server-application-2.9.3-SNAPSHOT.jar",
                          "cedar-user-server-application-2.9.2.jar"], sorted(result.stdout.split()))

    def test_a_service_whose_build_cannot_be_copied_does_not_launch(self):
        result = self.run_library(
            'exec() { echo "EXEC $*"; }; '
            'run_one_foreground group'
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("could not copy", result.stderr)
        self.assertNotIn("EXEC", result.stdout)

    def test_stop_refuses_an_unknown_port_owner_without_signalling_it(self):
        result = self.run_library(
            'port_owner() { echo 4242; }; '
            'process_command() { echo "/Applications/Docker.app/Contents/MacOS/com.docker.backend"; }; '
            'process_cwd() { echo "/"; }; '
            'remove_launchd_job() { return 1; }; '
            'kill() { [ "$1" = "-0" ] && return 0; echo SIGNALLED; return 0; }; '
            'stop_one group'
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("REFUSED TO STOP", result.stderr)
        self.assertNotIn("SIGNALLED", result.stdout + result.stderr)

    def test_a_process_macos_reports_as_exiting_is_exiting(self):
        for state, expected in (('E', 'exiting'), ('Es', 'exiting'), ('Z', 'exiting'), ('S', 'live')):
            with self.subTest(state=state):
                result = self.run_library(
                    f'ps() {{ echo " {state}"; }}; '
                    'if process_exiting $$; then echo exiting; else echo live; fi'
                )
                self.assertEqual(expected, result.stdout.strip(), result.stderr)

    def test_stop_waits_out_a_service_that_is_already_exiting(self):
        # The JVM stop_one recognised has begun shutting down by the time stop_port_processes looks
        # again: its command line reads "(java)" and it still holds the port for a moment.
        result = self.run_library(
            'ticks=0; '
            'process_command() { echo "(java)"; }; '
            'process_exiting() { return 0; }; '
            'kill() { [ "$1" = "-0" ] && return 0; echo SIGNALLED; }; '
            'port_owner() { [ "$ticks" -lt 3 ] && echo 4242; }; '
            'port_open() { [ "$ticks" -lt 3 ]; }; '
            'sleep() { ticks=$((ticks+1)); }; '
            'stop_port_processes resource 9007 4242'
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn('REFUSED', result.stderr)
        self.assertNotIn('SIGNALLED', result.stdout)

    def test_stop_still_refuses_a_live_foreign_managed_pid(self):
        result = self.run_library(
            'process_command() { echo "python unrelated.py"; }; '
            'process_exiting() { return 1; }; '
            'kill() { [ "$1" = "-0" ] && return 0; echo SIGNALLED; }; '
            'port_owner() { echo 4242; }; port_open() { return 0; }; sleep() { :; }; '
            'stop_port_processes resource 9007 4242'
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn('REFUSED TO STOP pid 4242', result.stderr)
        self.assertNotIn('SIGNALLED', result.stdout)

    def test_stop_still_refuses_a_live_foreign_port_owner(self):
        result = self.run_library(
            'process_command() { echo "python unrelated.py"; }; '
            'process_exiting() { return 1; }; '
            'kill() { [ "$1" = "-0" ] && return 0; echo SIGNALLED; }; '
            'port_owner() { echo 4242; }; port_open() { return 0; }; sleep() { :; }; '
            'stop_port_processes resource 9007 ""'
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn('REFUSED TO STOP port 9007', result.stderr)
        self.assertNotIn('SIGNALLED', result.stdout)

    def test_every_microservice_jvm_starts_with_the_base64_intrinsic_off(self):
        """CVE-2026-114938: the flag leads, and CEDAR_JAVA_OPTS follows it for every server."""
        with tempfile.TemporaryDirectory() as directory:
            binaries = Path(directory) / "bin"
            binaries.mkdir()
            java = binaries / "java"
            java.write_text("#!/bin/bash\n"
                            "printf '%s\\n' 'openjdk version \"21.0.2\" 2024-01-16' >&2\n"
                            'echo "ARGS: $*"\n')
            java.chmod(0o755)
            result = self.run_library(
                'stage_running_jar() { echo /staged/group.jar; }; '
                'scope_artifact_service_credentials() { :; }; '
                'run_one_foreground group',
                JAVA_HOME=directory, CEDAR_JAVA_OPTS="-Xmx2g",
            )

        self.assertIn(
            "ARGS: -XX:-UseBASE64Intrinsics -Xmx2g -jar /staged/group.jar server ",
            result.stdout, result.stderr)

    def test_local_source_additions_preserve_both_terminology_lists(self):
        def lists(**overrides):
            return subprocess.check_output(
                ["bash", "-c", 'source "$1"; printf "%s\\n" "$CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES" '
                 '"$CEDAR_TERMINOLOGY_LOCAL_ROOTS_ONTOLOGIES"', "profile",
                 str(DEVELOPMENT / "bin/util/set-env-generic.sh")],
                env={"PATH": os.environ["PATH"], "CEDAR_TERMINOLOGY_OBO_TAXONOMY": "true", **overrides},
                text=True).splitlines()

        defaults = lists()
        self.assertEqual(2, len(defaults))
        self.assertEqual(defaults, lists(CEDAR_TERMINOLOGY_ADDITIONAL_LOCAL_SOURCES=""))
        self.assertTrue(all("NCBITAXON" in value.split(",") for value in defaults))
        extra = "sample:*,other:ABC"
        self.assertEqual([value + "," + extra for value in defaults],
                         lists(CEDAR_TERMINOLOGY_ADDITIONAL_LOCAL_SOURCES=extra))

    def test_terminology_policy_is_local_to_the_catalog_and_explicit_override_wins(self):
        with tempfile.TemporaryDirectory() as directory:
            java = Path(directory) / "bin" / "java"
            java.parent.mkdir()
            java.write_text("""#!/bin/bash\necho 'openjdk version "21.0.2"' >&2\nprintf '%s\\n' "$@"\n""")
            java.chmod(0o755)
            policy = Path(directory) / "cedar-terminology.yml"
            policy.touch()
            def arguments(extra):
                return self.run_library(
                    'stage_running_jar() { echo /staged/terms.jar; }; '
                    'scope_artifact_service_credentials() { :; }; run_one_foreground terminology',
                    JAVA_HOME=directory, CEDAR_JAVA_OPTS=extra,
                    CEDAR_TERMINOLOGY_STORE_CATALOG=str(Path(directory) / "catalog.sqlite"),
                    CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES="EX",
                ).stdout
            flag = "-Dcedar.config.terminology.policyFile="
            self.assertIn(flag + str(policy), arguments(""))
            self.assertNotIn(str(policy), arguments(flag + "/custom.yml"))
            policy.unlink()
            self.assertNotIn(flag, arguments(""))

    def test_missing_jar_makes_native_start_fail(self):
        result = self.run_library(
            'port_open() { return 1; }; start_one artifact'
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("JAR MISSING", result.stdout)

    def test_missing_main_frontend_source_makes_native_start_fail(self):
        result = self.run_library(
            'port_open() { return 1; }; start_one ui-main'
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("SRC MISSING", result.stdout)

    def test_missing_microservice_config_makes_native_start_fail(self):
        result = self.run_library(
            'base="$CEDAR_HOME/cedar-group-server/cedar-group-server-application"; '
            'mkdir -p "$base/target"; '
            'touch "$base/target/cedar-group-server-application-$CEDAR_VERSION.jar"; '
            'port_open() { return 1; }; start_one group'
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("CONFIG MISSING", result.stdout)

    def test_the_only_auxiliary_port_is_a_dropwizard_service_admin_port(self):
        result = self.run_library('auxiliary_ports ui-main; echo --; auxiliary_ports group')

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["--", "9109"], result.stdout.split())

    def test_auxiliary_stop_accepts_an_owner_that_exited_during_inspection(self):
        for command in ('', '[java] <defunct>'):
            with self.subTest(command=command):
                result = self.run_library(
                    'auxiliary_ports() { echo 9109; }; '
                    'port_owner() { echo 4242; }; '
                    f'process_command() {{ echo "{command}"; }}; '
                    'port_open() { return 1; }; '
                    'kill() { echo SIGNALLED; }; stop_auxiliary_processes group'
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertNotIn('SIGNALLED', result.stdout)

    def test_auxiliary_stop_refuses_a_live_foreign_listener(self):
        # The listener has to be a pid that really exists. process_exiting() now asks ps for the
        # process state, and a fabricated pid is indistinguishable from one that has already gone
        # -- which is the correct reading for the code and the wrong fixture for this test. $$ is
        # the library's own shell, alive for the whole run. The kill stub answers the -0 liveness
        # probe silently so the SIGNALLED assertion still catches a real signal.
        result = self.run_library(
            'auxiliary_ports() { echo 9109; }; '
            'port_owner() { echo $$; }; port_open() { return 0; }; '
            'process_command() { echo "python unrelated.py"; }; '
            'kill() { if [ "$1" = "-0" ]; then return 0; fi; echo SIGNALLED; }; '
            'stop_auxiliary_processes group'
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn('REFUSED TO STOP', result.stderr)
        self.assertNotIn('SIGNALLED', result.stdout)

    def test_auxiliary_stop_rechecks_ownership_before_escalating(self):
        result = self.run_library(
            'auxiliary_ports() { echo 9109; }; '
            'port_owner() { if [ -f "$CEDAR_HOME/terminated" ]; then echo 4343; '
            'else echo 4242; fi; }; '
            'is_service_process() { [ "$2" = 4242 ]; }; '
            'verified_listener_root() { echo "$2"; }; '
            'terminate_tree() { touch "$CEDAR_HOME/terminated"; }; '
            'port_open() { return 0; }; sleep() { :; }; '
            'kill() { echo SIGNALLED; }; stop_auxiliary_processes group'
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn('REFUSED TO KILL', result.stderr)
        self.assertNotIn('SIGNALLED', result.stdout)

    def test_auxiliary_stop_waits_for_socket_release_after_kill(self):
        result = self.run_library(
            'auxiliary_ports() { echo 9109; }; port_owner() { echo 4242; }; '
            'is_service_process() { return 0; }; '
            'verified_listener_root() { echo "$2"; }; terminate_tree() { :; }; '
            'ticks=0; killed=0; '
            'kill() { killed=1; }; '
            'sleep() { if [ "$killed" = 1 ]; then ticks=$((ticks+1)); fi; }; '
            'port_open() { [ "$ticks" -lt 3 ]; }; stop_auxiliary_processes group'
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('stopped stale group', result.stdout)

    def test_auxiliary_stop_still_fails_if_the_port_survives_kill(self):
        result = self.run_library(
            'auxiliary_ports() { echo 9109; }; port_owner() { echo 4242; }; '
            'is_service_process() { return 0; }; '
            'verified_listener_root() { echo "$2"; }; terminate_tree() { :; }; '
            'port_open() { return 0; }; sleep() { :; }; '
            'kill() { echo "SIGNALLED $*"; }; stop_auxiliary_processes group'
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn('FAILED TO STOP', result.stderr)
        self.assertIn('SIGNALLED -KILL 4242', result.stdout)

    def test_start_refuses_a_stale_service_on_an_auxiliary_port(self):
        result = self.run_library(
            'port_open() { [ "$1" = 9109 ]; }; auxiliary_ports() { echo 9109; }; '
            'port_owner() { echo 4242; }; is_service_process() { return 0; }; '
            'start_one group'
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("stale CEDAR pid 4242 owns auxiliary port 9109", result.stderr)

    def test_macos_start_submits_a_non_restarting_launchd_job(self):
        result = self.run_library(
            'base="$CEDAR_HOME/cedar-group-server/cedar-group-server-application"; '
            'mkdir -p "$base/target" "$base/src/main/resources"; '
            'touch "$base/target/cedar-group-server-application-$CEDAR_VERSION.jar"; '
            'touch "$base/src/main/resources/config.yml"; '
            'port_open() { return 1; }; uname() { echo Darwin; }; '
            'remove_launchd_job() { return 1; }; launchd_job_pid() { echo 4242; }; '
            'process_alive() { return 0; }; '
            'launchctl() { printf "%s\\n" "$*"; }; '
            'start_one group'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("submit -l org.metadatacenter.cedar.native.group", result.stdout)
        self.assertIn("-- /bin/bash -c", result.stdout)
        self.assertIn('exec "$3" run-one "$4"', result.stdout)
        self.assertIn('PATH="$5" JAVA_HOME="$6"', result.stdout)
        self.assertIn(f"develop {SCRIPT} group", result.stdout)
        self.assertIn("launched group (pid 4242)", result.stdout)

    def test_controller_preserves_selected_node_before_homebrew(self):
        with tempfile.TemporaryDirectory() as directory:
            node = Path(directory) / 'node'
            node.write_text('#!/bin/sh\necho selected-node-24\n')
            node.chmod(0o755)
            result = self.run_library('node --version', PATH=directory + os.pathsep + os.environ['PATH'])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual('selected-node-24', result.stdout.strip())

    def test_linux_start_uses_the_background_launcher_and_not_launchd(self):
        """The other half of the branch above, which no test reached while every test said Darwin."""
        result = self.run_library(
            'base="$CEDAR_HOME/cedar-group-server/cedar-group-server-application"; '
            'mkdir -p "$base/target" "$base/src/main/resources"; '
            'touch "$base/target/cedar-group-server-application-$CEDAR_VERSION.jar"; '
            'touch "$base/src/main/resources/config.yml"; '
            'port_open() { return 1; }; uname() { echo Linux; }; '
            # Stands in for the launched service. setsid and nohup run programs rather than shell
            # functions, so the stand-in is a script of its own and not a function.
            'SCRIPT_PATH="$CEDAR_HOME/service"; printf "#!/bin/sh\\nexec sleep 2\\n" > "$SCRIPT_PATH"; '
            'chmod +x "$SCRIPT_PATH"; '
            'launchctl() { echo "launchctl reached on Linux: $*"; }; '
            'start_one group'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("launched group", result.stdout)
        self.assertNotIn("launchctl reached on Linux", result.stdout)
        self.assertNotIn("submit -l", result.stdout)

    @unittest.skipUnless(subprocess.run(["sh", "-c", "command -v setsid"],
                                        capture_output=True).returncode == 0,
                         "setsid is a Linux tool; macOS starts services through launchd")
    def test_linux_start_puts_each_service_in_a_session_of_its_own(self):
        """An interrupted cedarcli terminates its process group, which once held every service."""
        result = self.run_library(
            'base="$CEDAR_HOME/cedar-group-server/cedar-group-server-application"; '
            'mkdir -p "$base/target" "$base/src/main/resources"; '
            'touch "$base/target/cedar-group-server-application-$CEDAR_VERSION.jar"; '
            'touch "$base/src/main/resources/config.yml"; '
            'port_open() { return 1; }; uname() { echo Linux; }; '
            'SCRIPT_PATH="$CEDAR_HOME/service"; '
            'printf "#!/bin/sh\\necho \\"service \\$\\$\\" > \\"\\$CEDAR_HOME/service.pid\\"\\nexec sleep 5\\n" '
            '> "$SCRIPT_PATH"; chmod +x "$SCRIPT_PATH"; '
            'start_one group >/dev/null; '
            'for i in 1 2 3 4 5 6 7 8 9 10; do [ -s "$CEDAR_HOME/service.pid" ] && break; sleep 0.2; done; '
            'launched=$(cat "$(pidfile group)"); '
            'echo "launched=$launched"; cat "$CEDAR_HOME/service.pid"; '
            'echo "caller=$(ps -o sid= -p $$ | tr -d " ")"; '
            'echo "session=$(ps -o sid= -p "$launched" | tr -d " ")"; '
            'kill "$launched"'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        service = next(line.split()[1] for line in result.stdout.splitlines()
                       if line.startswith("service "))
        # The pidfile names the service itself, not a launcher standing between them.
        self.assertEqual(values["launched"], service)
        # The service leads a session of its own, out of reach of the caller's group and terminal.
        self.assertEqual(values["launched"], values["session"])
        self.assertNotEqual(values["caller"], values["session"])

    def test_macos_start_refuses_a_job_launchd_would_start_without_a_profile(self):
        """launchd hands a submitted job its own environment, so an unnamed profile is fatal."""
        result = self.run_library(
            'unset CEDAR_PROFILE; '
            'base="$CEDAR_HOME/cedar-group-server/cedar-group-server-application"; '
            'mkdir -p "$base/target" "$base/src/main/resources"; '
            'touch "$base/target/cedar-group-server-application-$CEDAR_VERSION.jar"; '
            'touch "$base/src/main/resources/config.yml"; '
            'port_open() { return 1; }; uname() { echo Darwin; }; '
            'remove_launchd_job() { return 1; }; launchd_job_pid() { echo 4242; }; '
            'process_alive() { return 0; }; '
            'launchctl() { printf "%s\\n" "$*"; }; '
            'start_one group'
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("CEDAR_PROFILE is not set", result.stderr)
        self.assertNotIn("submit -l", result.stdout)

    def test_start_launches_without_claiming_the_service_runs(self):
        """A submitted job restarts on exit, so a PID alone never proves a service runs."""
        result = self.run_library(
            'base="$CEDAR_HOME/cedar-group-server/cedar-group-server-application"; '
            'mkdir -p "$base/target" "$base/src/main/resources"; '
            'touch "$base/target/cedar-group-server-application-$CEDAR_VERSION.jar"; '
            'touch "$base/src/main/resources/config.yml"; '
            'port_open() { return 1; }; uname() { echo Darwin; }; '
            'remove_launchd_job() { echo "removed $1"; }; launchd_job_pid() { echo 4242; }; '
            'launchctl() { printf "%s\\n" "$*"; }; '
            'start_one group'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("launched group (pid 4242)", result.stdout)
        self.assertNotIn("started group", result.stdout)

    def test_the_readiness_gate_reports_each_service_as_it_arrives(self):
        """The set is polled together, so the cost is the slowest service and not their sum."""
        result = self.run_library(
            'health_of() { echo healthy; }; await_ready group messaging'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("ready group", result.stdout)
        self.assertIn("ready messaging", result.stdout)

    def test_the_readiness_gate_names_a_service_that_never_serves(self):
        """What the removed per-service survival check reported, for every later failure too."""
        result = self.run_library(
            'START_READY_TIMEOUT=1; '
            'echo "Cannot reach Neo4j" >> "$(logfile group)"; '
            'health_of() { echo starting; }; '
            'remove_launchd_job() { echo "removed $1"; }; '
            'await_ready group'
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("never became healthy", result.stderr)
        self.assertIn("Cannot reach Neo4j", result.stderr)
        self.assertIn("removed group", result.stdout)

    def test_the_readiness_gate_says_which_dependency_an_unhealthy_service_waits_on(self):
        """A missing Keycloak used to look like a hang until the whole set timed out."""
        result = self.run_library(
            'START_READY_TIMEOUT=2; '
            'health_of() { echo UNHEALTHY; }; admin_port() { echo 9109; }; '
            'curl() { printf "%s" \'{"deadlocks":{"healthy":true},'
            '"keycloak-signing-keys":{"healthy":false,'
            '"message":"The key set is unreachable: ConnectException: Connection refused"}}\'; }; '
            'remove_launchd_job() { :; }; '
            'await_ready group messaging'
        )

        self.assertNotEqual(0, result.returncode)
        waiting = [line for line in result.stdout.splitlines() if "waiting on" in line]
        # Both services fail on the same cause, so it is reported once, naming both, and is not
        # repeated on every pass while it stays the same.
        self.assertEqual(
            ["  waiting on group, messaging: keycloak-signing-keys: "
             "The key set is unreachable: ConnectException: Connection refused"],
            waiting)
        self.assertIn("Keycloak is not answering; cedarcli native start infra starts it.", result.stdout)
        self.assertNotIn("deadlocks", result.stdout)
        self.assertIn("failing check keycloak-signing-keys", result.stderr)

    def test_the_readiness_gate_waits_for_nothing_when_nothing_launched(self):
        result = self.run_library('await_ready')

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("Waiting for", result.stdout)

    def test_the_health_probe_outlasts_a_slow_dependency_inside_a_health_report(self):
        """Terminology answers in milliseconds, and in up to two seconds while it refreshes."""
        result = self.run_library(
            'curl() { printf "%s\\n" "$*" > "$CEDAR_HOME/probe-arguments"; echo 200; }; '
            'health_of terminology; cat "$CEDAR_HOME/probe-arguments"'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("healthy", result.stdout)
        timeout = result.stdout.split("-m ", 1)[1].split(" ", 1)[0]
        self.assertGreaterEqual(int(timeout), 3, result.stdout)

    def test_a_probe_that_times_out_is_slow_rather_than_starting(self):
        """A serving process that cannot answer in time has not been told it is booting.

        Saying `starting` for a timeout read as a server on its way up, so an operator waited for
        something that had already arrived, and the gate refused a stack that was serving.
        """
        result = self.run_library(
            'curl() { echo 000; return 28; }; port_open() { return 0; }; '
            'health_of terminology'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("slow", result.stdout.strip())

    def test_an_admin_port_not_yet_bound_is_still_starting(self):
        """A service whose application port is open before its admin connector binds is booting."""
        result = self.run_library(
            'curl() { echo 000; return 7; }; port_open() { return 0; }; '
            'health_of terminology'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("starting", result.stdout.strip())

    def test_a_timed_out_probe_against_a_closed_port_is_down(self):
        result = self.run_library(
            'curl() { echo 000; return 28; }; port_open() { return 1; }; '
            'health_of terminology'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("down", result.stdout.strip())

    def test_frontend_health_reports_a_compiler_that_never_answers_as_slow(self):
        """A frontend compiling its bundle serves nothing yet and is not failing."""
        result = self.run_library(
            'app_port() { echo 4220; }; admin_port() { echo 0; }; '
            'curl() { printf 000; return 28; }; port_open() { return 0; }; '
            'health_of ui-openview'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("slow", result.stdout.strip())

    def test_logs_resolves_the_two_logs_a_service_writes(self):
        result = self.run_library(
            'echo "stdout:$(logfile terminology)"; '
            'echo "appender:$(dropwizard_logfile terminology)"; '
            'echo "frontend:$(dropwizard_logfile ui-main)"'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("stdout:", result.stdout)
        self.assertIn("/log/cedar-terminology-server.log", result.stdout)
        self.assertIn("/log/cedar-terminology-server/dropwizard.log", result.stdout)
        # A frontend declares no appender, so there is no second log to offer for one.
        self.assertIn("frontend:\n", result.stdout)

    def test_the_dropwizard_log_is_where_the_service_config_says_it_is(self):
        """The controller derives this path; each service's config.yml is what actually sets it."""
        config = (DEVELOPMENT.parent / "cedar-terminology-server"
                  / "cedar-terminology-server-application"
                  / "src/main/resources/config.yml")
        if not config.is_file():
            self.skipTest("cedar-terminology-server is not checked out beside cedar-development")
        # The application log, which is the one the controller offers. A service config declares
        # more than one file appender — the request log above `logging:` has a
        # `currentLogFilename` of its own — so the block has to be chosen rather than the first
        # match taken, or the assertion quietly compares against the access log.
        lines = config.read_text().splitlines()
        logging_at = next((number for number, line in enumerate(lines) if line.startswith("logging:")), None)
        self.assertIsNotNone(logging_at, f"{config} declares no top-level logging block")
        declared = [line.split("currentLogFilename:")[1].strip()
                    for line in lines[logging_at:]
                    if "currentLogFilename:" in line]
        self.assertEqual(1, len(declared),
                         f"expected one application log appender, found {declared}")

        result = self.run_library('dropwizard_logfile terminology')

        self.assertEqual(0, result.returncode, result.stderr)
        derived = result.stdout.strip()
        expected = declared[0].replace("${CEDAR_HOME}", os.environ.get("CEDAR_HOME", ""))
        self.assertEqual(Path(expected).name, Path(derived).name)
        self.assertEqual(Path(expected).parent.name, Path(derived).parent.name)

    def test_logs_refuses_a_service_it_does_not_manage(self):
        result = self.run_library('follow_log bogus')

        self.assertEqual(2, result.returncode)
        self.assertIn("unknown service 'bogus'", result.stderr)

    def test_logs_refuses_a_dropwizard_log_no_frontend_writes(self):
        result = self.run_library('follow_log ui-main --dropwizard')

        self.assertEqual(2, result.returncode)
        self.assertIn("declares no Dropwizard appender", result.stderr)

    def test_logs_refuses_a_line_count_that_is_not_a_number(self):
        result = self.run_library('follow_log terminology -n twenty')

        self.assertEqual(2, result.returncode)
        self.assertIn("--lines takes a number", result.stderr)

    def test_logs_refuses_more_than_the_one_log_it_can_follow(self):
        result = self.run_library('follow_log terminology user')

        self.assertEqual(2, result.returncode)
        self.assertIn("follows one service", result.stderr)

    def test_logs_says_which_log_is_missing_rather_than_following_nothing(self):
        # The harness CEDAR_HOME is empty, so no service has written a log into it.
        result = self.run_library('follow_log terminology')

        self.assertEqual(1, result.returncode)
        self.assertIn("has written no log yet at", result.stderr)
        self.assertIn("cedar-terminology-server.log", result.stderr)

    def test_stop_removes_a_launchd_job_and_its_pidfile(self):
        result = self.run_library(
            'echo 4242 > "$(pidfile group)"; '
            'remove_launchd_job() { return 0; }; port_open() { return 1; }; '
            'stop_one group; [ ! -e "$(pidfile group)" ]'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("stopped group (pid 4242)", result.stdout)

    def test_related_stop_scripts_scope_the_process_they_signal(self):
        keycloak = (DEVELOPMENT / "bin/util/services-generic/killkeycloak.sh").read_text()
        opensearch = (DEVELOPMENT / "bin/util/services-osx/stopopensearch.sh").read_text()
        aliases = (DEVELOPMENT / "bin/util/set-infra-aliases-osx.sh").read_text()
        start_infra = (DEVELOPMENT / "bin/util/services-generic/startinfra.sh").read_text()
        stop_infra = (DEVELOPMENT / "bin/util/services-generic/stopinfra.sh").read_text()

        self.assertIn('case "$command"', keycloak)
        self.assertIn('$CEDAR_KEYCLOAK_HOME', keycloak)
        self.assertIn('case "${OS_COMMAND}"', opensearch)
        self.assertIn('"${OS_PREFIX}"', opensearch)
        self.assertNotIn("pgrep gulp", aliases)
        self.assertIn("cedar-services.sh stop ui-main", aliases)
        self.assertIn("startmongo || CEDAR_INFRA_FAILED=1", start_infra)
        self.assertIn("stopmongo || CEDAR_INFRA_FAILED=1", stop_infra)

    def test_running_inventory_ignores_foreign_port_owners(self):
        result = self.run_library(
            'port_owner() { echo 4242; }; '
            'process_command() { echo "/Applications/Docker.app/Contents/MacOS/com.docker.backend"; }; '
            'process_cwd() { echo "/"; }; '
            'running group'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stdout.strip())

    def test_health_checks_only_the_named_services(self):
        result = self.run_library(
            'names() { printf "%s\\n" "$@"; }; '
            'health_of() { [ "$1" = terminology ] && echo healthy || echo down; }; '
            'health terminology'
        )

        self.assertEqual(0, result.returncode, result.stderr)

    def test_health_fails_when_a_selected_service_is_unhealthy(self):
        result = self.run_library(
            'names() { printf "%s\\n" "$@"; }; '
            'health_of() { echo down; }; '
            'health terminology'
        )

        self.assertNotEqual(0, result.returncode)

    def test_health_prints_each_result_and_a_failure_summary(self):
        result = self.run_library(
            'health_of() { case "$1" in group) echo healthy;; terminology) echo slow;; *) echo down;; esac; }; '
            'health group terminology ui-main'
        )
        self.assertEqual(1, result.returncode)
        self.assertRegex(result.stdout, r'group\s+healthy')
        self.assertRegex(result.stdout, r'terminology\s+slow')
        self.assertRegex(result.stdout, r'ui-main\s+down')
        self.assertIn('Health check failed: 2 of 3 selected services', result.stdout)
        self.assertNotIn('--group microservices', result.stdout)

    def test_health_prints_success_for_a_healthy_group(self):
        result = self.run_library('health_of() { echo healthy; }; health group terminology')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('Healthy: all 2 selected services passed.', result.stdout)
        self.assertNotIn('failed', result.stdout)

    def test_default_health_explains_static_frontend_hosts_when_frontends_fail(self):
        result = self.run_library(
            'names() { printf "%s\\n" group ui-main; }; '
            'health_of() { [ "$1" = group ] && echo healthy || echo down; }; health'
        )
        self.assertEqual(1, result.returncode)
        self.assertIn('1 of 2 selected services', result.stdout)
        self.assertIn('cedarcli native health --group microservices', result.stdout)

    def test_angular_frontends_clear_generated_cache_and_prefer_their_local_cli(self):
        script = SCRIPT.read_text()

        self.assertIn('ng="./node_modules/.bin/ng"', script)
        self.assertIn('[ -x "$ng" ] || ng=$(command -v ng)', script)
        self.assertIn('"$ng" cache clean || return 1', script)
        self.assertIn('exec "$ng" serve --port "$app"', script)

    def test_frontend_health_rejects_a_listening_failed_compiler(self):
        result = self.run_library(
            'app_port() { echo 4220; }; admin_port() { echo 0; }; '
            'curl() { printf 404; }; port_open() { return 0; }; '
            'health_of ui-openview'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("UNHEALTHY", result.stdout.strip())

    def test_frontend_health_accepts_a_served_application(self):
        result = self.run_library(
            'app_port() { echo 4220; }; admin_port() { echo 0; }; '
            'curl() { printf 200; }; port_open() { return 0; }; '
            'health_of ui-openview'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("healthy", result.stdout.strip())

    def test_status_defers_docker_owned_services_to_docker_status(self):
        result = self.run_library(
            'names() { printf "group\\nartifact\\n"; }; '
            'service_port_owner() { return 1; }; '
            'port_owner() { [ "$1" = 9009 ] && echo 4242; }; '
            'port_open() { [ "$1" = 9009 ]; }; '
            'process_command() { echo "/Applications/Docker.app/Contents/MacOS/com.docker.backend"; }; '
            'docker_service_running() { [ "$1" = artifact ]; }; '
            'binary_of() { echo -; }; '
            'logfile() { echo "$CEDAR_HOME/missing.log"; }; '
            'health_of() { echo SHOULD_NOT_BE_USED; }; '
            'status'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertRegex(result.stdout, r"group\s+docker\s+up\s+docker")
        self.assertRegex(result.stdout, r"artifact\s+docker\s+internal\s+docker")
        self.assertIn("run cedarcli docker status for container health", result.stdout)
        self.assertNotIn("native healthy:", result.stdout)
        self.assertNotIn("!4242", result.stdout)
        self.assertNotIn("SHOULD_NOT_BE_USED", result.stdout)
        self.assertNotIn("ERROR:", result.stdout)

    def test_status_keeps_a_real_foreign_listener_as_an_error(self):
        result = self.run_library(
            'names() { echo group; }; '
            'service_port_owner() { return 1; }; '
            'port_owner() { echo 4242; }; '
            'port_open() { return 0; }; '
            'process_command() { echo "python unrelated.py"; }; '
            'docker_service_running() { return 1; }; '
            'binary_of() { echo -; }; '
            'logfile() { echo "$CEDAR_HOME/missing.log"; }; '
            'health_of() { echo starting; }; '
            'status'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertRegex(result.stdout, r"group\s+!4242\s+up\s+starting")
        self.assertIn("ERROR: 1 service port(s) marked !pid", result.stdout)
        self.assertNotIn("cedarcli docker status", result.stdout)

    def test_machine_status_contains_the_fields_needed_by_cedarcli(self):
        result = self.run_library(
            'names() { echo group; }; '
            'pidfile() { echo /does/not/exist; }; '
            'app_port() { echo 9009; }; '
            'service_port_owner() { echo 4242; }; '
            'port_open() { return 0; }; '
            'health_of() { echo healthy; }; '
            'binary_of() { echo current; }; '
            'logfile() { echo "$CEDAR_HOME/missing.log"; }; '
            'status_tsv'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            "service\tpid\tport\tlistener\thealth\tbinary\tlog_errors\n"
            "group\t~4242\t9009\tup\thealthy\tcurrent\t0\n",
            result.stdout,
        )

    def test_status_follows_a_job_launchd_started_again_under_a_new_pid(self):
        # The first attempt, which the pidfile names, has exited. launchd runs the job as 4242.
        result = self.run_library(
            'names() { echo ui-workspace; }; '
            'pidfile() { echo "$CEDAR_HOME/ui-workspace.pid"; }; '
            'echo 1111 > "$CEDAR_HOME/ui-workspace.pid"; '
            'app_port() { echo 4201; }; uname() { echo Darwin; }; '
            'launchd_job_pid() { echo 4242; }; '
            'kill() { [ "$2" = 4242 ]; }; '
            'is_service_process() { [ "$2" = 4242 ]; }; '
            'service_port_owner() { echo 4242; }; '
            'port_open() { return 0; }; '
            'health_of() { echo healthy; }; '
            'binary_of() { echo current; }; '
            'logfile() { echo "$CEDAR_HOME/missing.log"; }; '
            'status_tsv'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            "service\tpid\tport\tlistener\thealth\tbinary\tlog_errors\n"
            "ui-workspace\t4242\t4201\tup\thealthy\tcurrent\t0\n",
            result.stdout,
        )

    def test_status_still_marks_a_process_launchd_does_not_run_as_started_elsewhere(self):
        result = self.run_library(
            'names() { echo ui-workspace; }; '
            'pidfile() { echo "$CEDAR_HOME/ui-workspace.pid"; }; '
            'app_port() { echo 4201; }; uname() { echo Darwin; }; '
            'launchd_job_pid() { :; }; '
            'service_port_owner() { echo 4242; }; '
            'port_open() { return 0; }; '
            'health_of() { echo healthy; }; '
            'binary_of() { echo current; }; '
            'logfile() { echo "$CEDAR_HOME/missing.log"; }; '
            'status_tsv'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("ui-workspace\t~4242\t4201", result.stdout)

    def test_log_error_count_counts_error_events_not_exception_words(self):
        result = self.run_library(
            'log="$CEDAR_HOME/service.log"; '
            'printf "%s\\n" '
            '"WARN [ts] CedarCedarExceptionMapper: Folder not found" '
            '"java.lang.Exception: expected client outcome" '
            '"INFO [ts] service: recovered from earlier ERROR" '
            '"|-ERROR in ch.qos.logback.core: internal configuration chatter" '
            '"ERROR [ts] service: dependency failed" '
            '"ERROR [ts] service: second failure" > "$log"; '
            'log_error_count "$log"'
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("2", result.stdout.strip())


if __name__ == "__main__":
    unittest.main()
