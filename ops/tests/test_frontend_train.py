import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'build'))

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import tarfile
import tempfile
import threading
import unittest
import urllib.error
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frontend_train


VERSION = "2.9.3-dev.20260824.1847"
MODEL_NAME = "@org.metadatacenter/cedar-model-typescript-library"
MODEL_VERSION = "1.0.3-dev.example"
CEE_NAME = "@org.metadatacenter/cedar-embeddable-editor"
CEE_VERSION = "2.0.2-dev.example"


class FrontendPreparationScheduleTest(unittest.TestCase):
    def test_independent_frontend_overlaps_designer_but_host_waits(self):
        barrier = threading.Barrier(2, timeout=5)
        finished = set()
        dependencies = {'tokens': set(), 'picker': {'tokens'}, 'ced': {'tokens', 'picker'},
                        'workspace': {'tokens'}, 'host': {'ced', 'picker'}}

        def prepare(name):
            self.assertTrue(dependencies[name] <= finished)
            if name in {'ced', 'workspace'}:
                barrier.wait()
            finished.add(name)
            return name

        results = frontend_train.prepare_dependency_graph(dependencies, prepare, 2)
        self.assertEqual(set(dependencies), set(results))
        self.assertEqual(set(dependencies), finished)

    def test_failed_component_never_starts_its_consumer(self):
        seen = []
        def prepare(name):
            seen.append(name)
            raise RuntimeError('designer test failed')
        with self.assertRaisesRegex(RuntimeError, 'designer test failed'):
            frontend_train.prepare_dependency_graph({'ced': set(), 'host': {'ced'}}, prepare, 2)
        self.assertEqual(['ced'], seen)

    def test_cycle_or_unknown_dependency_refuses_before_any_publication(self):
        for dependencies in ({'ced': {'host'}, 'host': {'ced'}}, {'ced': {'missing'}}):
            with patch.object(frontend_train, 'publish_component') as publish:
                with self.assertRaisesRegex(ValueError, 'cycle or unknown'):
                    frontend_train.prepare_dependency_graph(dependencies, publish, 2)
                publish.assert_not_called()


def write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def verification_fixture(root):
    config = json.loads((Path(__file__).resolve().parents[1] / 'build/frontend-train.json').read_text())
    model = next(r for r in config['surfaces'] if r['repository'] == 'cedar-model-typescript-library')
    model.update(repository='model', reactorName='model')
    path = root / 'verification.json'
    write(path, {'surfaces': [model]})
    return path


def dependency_files(root: Path, name: str, published: str, version: str) -> None:
    alias = version if name == published else f"npm:{published}@{version}"
    write(root / "package.json", {"dependencies": {name: alias}})
    write(root / "package-lock.json", {
        "packages": {
            "": {"dependencies": {name: alias}},
            f"node_modules/{name}": {"version": version, "integrity": "sha512-example"},
        },
    })


def commit(repository: Path, timestamp: str = "2026-08-25T22:04:26Z") -> str:
    subprocess.run(["git", "init", "--quiet"], cwd=repository, check=True)
    subprocess.run(["git", "add", "."], cwd=repository, check=True)
    environment = os.environ.copy()
    environment.update({
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.org",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.org",
        "GIT_AUTHOR_DATE": timestamp, "GIT_COMMITTER_DATE": timestamp,
    })
    subprocess.run(["git", "commit", "--quiet", "-m", "fixture"],
                   cwd=repository, env=environment, check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repository,
                          text=True, capture_output=True, check=True).stdout.strip()


class RegistryReadRetryTest(unittest.TestCase):
    """A train stopped on one 60-second read timeout and needed a manual resume."""

    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return self.body

    def read_with(self, outcomes):
        delays = []
        calls = iter(outcomes)

        def urlopen(request, timeout):
            outcome = next(calls)
            if isinstance(outcome, BaseException):
                raise outcome
            return self.Response(outcome)

        with patch.object(frontend_train.urllib.request, "urlopen", side_effect=urlopen) as opened:
            result = frontend_train.fetch("https://nexus.example/x", sleeper=delays.append)
        return result, opened.call_count, delays

    def test_a_read_timeout_is_tried_again(self):
        result, calls, delays = self.read_with([TimeoutError("The read operation timed out"), b"ok"])
        self.assertEqual((b"ok", 2, [10]), (result, calls, delays))

    def test_a_failed_connection_is_tried_again(self):
        refused = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
        result, calls, _ = self.read_with([refused, ConnectionResetError(), b"ok"])
        self.assertEqual((b"ok", 3), (result, calls))

    def test_the_retries_are_bounded(self):
        with self.assertRaises(TimeoutError):
            self.read_with([TimeoutError()] * frontend_train.FETCH_ATTEMPTS + [b"never"])

    def test_an_http_500_is_never_retried(self):
        spent = urllib.error.HTTPError("https://nexus.example/x", 500, "Server Error", {}, None)
        with patch.object(frontend_train.urllib.request, "urlopen", side_effect=spent) as opened:
            with self.assertRaises(urllib.error.HTTPError):
                frontend_train.fetch("https://nexus.example/x", sleeper=self.fail)
        self.assertEqual(1, opened.call_count)

    def test_a_refused_certificate_is_not_retried(self):
        refused = urllib.error.URLError(ValueError("certificate verify failed"))
        with patch.object(frontend_train.urllib.request, "urlopen", side_effect=refused) as opened:
            with self.assertRaises(urllib.error.URLError):
                frontend_train.fetch("https://nexus.example/x", sleeper=self.fail)
        self.assertEqual(1, opened.call_count)


class FrontendTrainTest(unittest.TestCase):
    def test_workspace_configures_without_a_workstation_profile_and_preserves_server_overrides(self):
        config = json.loads((Path(__file__).resolve().parents[1] / 'build/frontend-train.json').read_text())
        configure = Path(__file__).resolve().parents[3] / 'cedar-workspace' / 'tools' / 'workspace.mjs'
        self.assertTrue(configure.is_file(), 'check out cedar-workspace/tools for the configuration contract')
        cases = [({}, True, 'metadatacenter.orgx'), ({
            'CEDAR_FRONTEND_BEHAVIOR': 'server',
            'CEDAR_FRONTEND_TARGET': 'production',
            'CEDAR_FRONTEND_production_UI_HOST': 'example.org',
            'CEDAR_FRONTEND_production_REST_HOST': 'api.example.org',
            'CEDAR_SOURCE_COMMIT': 'a' * 40,
        }, False, 'api.example.org')]
        for overrides, development, rest_host in cases:
            with self.subTest(development=development), tempfile.TemporaryDirectory() as directory, \
                    patch.dict(os.environ, {'PATH': os.environ['PATH'], **overrides}, clear=True):
                root = Path(directory)
                write(root / 'app/config/src/embeddable-editor-config.json', {'preserved': True})
                environment = frontend_train.verification_environment(
                    config, {'version': VERSION}, 'cedar-workspace', root)
                runner = root / 'configure.mjs'
                runner.write_text('const {configure} = await import(process.argv[2]); '
                                  'await configure(process.argv[3]);\n')
                result = subprocess.run(['node', str(runner), configure.as_uri(), str(root)],
                                        env=environment, capture_output=True, text=True)
                self.assertEqual(0, result.returncode, result.stderr)
                output = root / 'app/config'
                urls = json.loads((output / 'url-service.conf.json').read_text())
                self.assertEqual(f'https://resource.{rest_host}', urls['resourceRestAPI'])
                cee = json.loads((output / 'embeddable-editor-config.json').read_text())
                self.assertTrue(cee['preserved'])
                self.assertEqual(f'https://terminology.{rest_host}/', cee['terminologyBaseUrl'])
                script = (output / 'version.js').read_text()
                self.assertIn(f'window.cedarDevelopmentMode = {str(development).lower()};', script)
                self.assertIn(f'window.cedarVersion = "{VERSION}";', script)

    def test_prepared_builds_overlap_repositories_and_fail_before_evidence(self):
        import threading
        barrier = threading.Barrier(2)
        seen = []
        frontends = [dict(repository=r, preparedBuild=dict(directory=d, commands=[['build']]))
                     for r, d in [('a', 'one'), ('a', 'two'), ('b', 'one')]]
        def run(command, root, environment):
            self.assertEqual('3', environment['NG_BUILD_MAX_WORKERS'])
            self.assertEqual(os.environ['PATH'], environment['PATH'])
            if root.name == 'one':
                barrier.wait(timeout=5)
            else:
                self.assertIn(('a', 'one'), seen)
            seen.append((root.parent.name, root.name))
        with patch.object(frontend_train, 'run_command', side_effect=run):
            frontend_train.build_prepared_frontends(frontends, Path('/isolated'), 2, 3)
        self.assertEqual(3, len(seen))
        with patch.object(frontend_train, 'run_command', side_effect=RuntimeError('failed')):
            with self.assertRaisesRegex(RuntimeError, 'failed'):
                frontend_train.build_prepared_frontends(frontends, Path('/isolated'), 2, 3)

    def test_verified_production_output_is_fresh_and_never_rebuilt(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            frontend = dict(repository='app', preparedBuild=dict(directory='.',
                verifiedBuildCommand=['npm', 'run', 'build'], output='dist'))
            config = {'surfaces': [dict(repository='app', directory='.', reactorName='app',
                setup=[], verify=[['npm', 'run', 'build'], ['browser-tests']])]}
            output = workspace / 'app/dist'
            output.mkdir(parents=True)
            (output / 'stale.js').write_text('previous build')
            frontend_train.clear_verified_outputs([frontend], workspace, config)
            self.assertFalse(output.exists())
            with patch.object(frontend_train, 'run_command') as run:
                with self.assertRaisesRegex(RuntimeError, 'did not produce'):
                    frontend_train.build_prepared_frontends([frontend], workspace)
                output.mkdir()
                with self.assertRaisesRegex(RuntimeError, 'did not produce'):
                    frontend_train.build_prepared_frontends([frontend], workspace)
                (output / 'tested.js').write_text('exact tested bytes')
                before = frontend_train.path_sha256(output)
                frontend_train.build_prepared_frontends([frontend], workspace)
                self.assertEqual(before, frontend_train.path_sha256(output))
                run.assert_not_called()
            config['surfaces'][0]['verify'].remove(['npm', 'run', 'build'])
            with self.assertRaisesRegex(ValueError, 'verification recipe'):
                frontend_train.clear_verified_outputs([frontend], workspace, config)
            self.assertEqual(before, frontend_train.path_sha256(output))

    def test_verified_output_cleanup_cannot_remove_repository_or_external_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            root = workspace / 'app'
            root.mkdir()
            (root / 'keep').write_text('source')
            for path in ('.', '..', '../outside'):
                frontend = dict(repository='app', preparedBuild=dict(output=path))
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'inside its repository'):
                    frontend_train.verified_output_paths(frontend, workspace)
            self.assertEqual('source', (root / 'keep').read_text())

    def test_picker_publication_records_verified_identity_without_waiting_for_cee(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            picker = dict(id='cetp', name='picker', version='1.0.0',
                          repository='picker', revision='abc')
            plan = dict(version=VERSION, registry='registry', components=[picker])
            write(state / 'npm' / 'trains' / f'{VERSION}.json', plan)
            args = argparse.Namespace(version=VERSION, state=state)
            with patch.object(frontend_train, 'publish_component') as publish, \
                 patch.object(frontend_train, 'verify_record', return_value={'integrity': 'verified'}):
                frontend_train.publish_picker(args)
            publish.assert_called_once_with(args, plan, picker)
            record = json.loads((state / 'npm' / 'picker' / 'completed' / f'{VERSION}.json').read_text())
            self.assertEqual('abc', record['expected']['revision'])
            self.assertEqual('verified', record['package']['integrity'])

    def test_verified_package_is_fresh_and_not_rebuilt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            component = dict(repository='component', stagedPackage='dist/package',
                             name='component', version='1.0.0', distCommand=['build'],
                             verificationBuildsPackage=True)
            staged = root / component['stagedPackage']
            write(staged / 'package.json', {'name': 'stale'})
            def verify(command, cwd, environment):
                self.assertFalse(staged.exists())
                self.assertEqual(['verify'], command)
                write(staged / 'package.json', {'name': 'component', 'version': '1.0.0'})
            with patch.object(frontend_train, 'verification_environment', return_value={}), \
                 patch.object(frontend_train.frontend_inventory, 'commands', return_value=[['verify']]), \
                 patch.object(frontend_train, 'run_command', side_effect=verify) as run:
                self.assertEqual(staged, frontend_train.verify_component_package({}, {}, component, root, root))
                self.assertEqual(1, run.call_count)
                with patch.object(frontend_train, 'run_command'):
                    with self.assertRaises(FileNotFoundError):
                        frontend_train.verify_component_package({}, {}, component, root, root)
                    self.assertFalse(staged.exists())

    def test_surface_workers_overlap_repositories_but_preserve_shared_repository_order(self):
        import threading
        barrier = threading.Barrier(2)
        seen = []
        surfaces = [dict(repository=r, directory=d, release=True) for r,d in
                    [('a','one'),('a','two'),('b','one')]]
        def run(command, root, environment):
            self.assertEqual('3', environment['VITEST_MAX_WORKERS'])
            if root.name == 'one':
                barrier.wait(timeout=5)
            else:
                self.assertIn(('a','one'), seen)
            seen.append((root.parent.name, root.name))
        with patch.object(frontend_train.frontend_inventory, 'surfaces', return_value=surfaces), \
             patch.object(frontend_train.frontend_inventory, 'commands', return_value=[['npm','test']]), \
             patch.object(frontend_train, 'verification_environment', side_effect=lambda *args: {}), \
             patch.object(frontend_train, 'run_command', side_effect=run):
            frontend_train.verify_surfaces({}, {}, Path('/isolated'), jobs=2, workers=3)
        self.assertEqual(3, len(seen))

    def test_integration_checks_use_verified_train_bundle_bytes(self):
        import io
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
            info = tarfile.TarInfo('package/cee.js')
            info.size = 6
            archive.addfile(info, io.BytesIO(b'bundle'))
        content = buffer.getvalue()
        config = {'surfaces': [dict(repository='designer', directory='.', reactorName='designer',
            setup=[], verify=[['npm','test']], integrationInputs=[
                dict(variable='CEF_BUNDLE', repository='cee', bundle='cee.js')])]}
        plan = {'version':VERSION,'registry':'https://example.org', 'cee':{'repository':'cee'}}
        verified = {'tarball':'https://example.org/cee.tgz',
                    'tarballSha256':hashlib.sha256(content).hexdigest()}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(frontend_train, 'verify_record', return_value=verified), \
                patch.object(frontend_train, 'fetch', return_value=content):
            environment = frontend_train.verification_environment(config, plan, 'designer', Path(directory))
            self.assertEqual(b'bundle', Path(environment['CEF_BUNDLE']).read_bytes())
            self.assertIn('.frontend-checks', environment['CEF_BUNDLE'])
            with patch.object(frontend_train, 'fetch', return_value=b'changed'):
                with self.assertRaisesRegex(RuntimeError, 'changed after verification'):
                    frontend_train.verification_environment(config, plan, 'designer', Path(directory))

    def test_shared_tokens_follow_every_ui_consumer(self):
        config = json.loads((Path(__file__).resolve().parents[1] / "build/frontend-train.json").read_text())
        tokens = next(c for c in config['components'] if c['id'] == 'tokens')
        self.assertEqual(tokens['workspaceConsumers'], [
            {'repository': 'cedar-research', 'name': 'cedar-research'},
            {'repository': 'cedar-terminology', 'name': 'cedar-research'},
        ])
        private = {c['repository'] for c in tokens['workspaceConsumers']}
        self.assertTrue(private.isdisjoint(f['repository'] for f in config['frontends']))
        consumers = {c['repository']: c for c in tokens['consumers']}
        self.assertEqual(set(consumers), {
            'cedar-embeddable-editor', 'cedar-embeddable-designer',
            'cedar-embeddable-term-picker', 'cedar-workspace', 'cedar-openview',
            'cedar-monitoring', 'cedar-bridging', 'cedar-template-designer',
            'cedar-template-editor',
        })
        for repo, consumer in consumers.items():
            prefix = repo + '-src/' if repo in ('cedar-openview', 'cedar-monitoring', 'cedar-bridging') else ''
            self.assertEqual(prefix + 'package.json', consumer['manifest'])
            self.assertEqual(prefix + 'package-lock.json', consumer['lock'])
        self.assertEqual(['npm', 'run', 'prepare:components'],
                         consumers['cedar-template-designer']['restageCommand'])

    def test_build_commands_disable_angular_disk_cache_and_decode_signals(self):
        completed = subprocess.CompletedProcess([], -6)
        with patch.object(frontend_train.subprocess, "run", return_value=completed) as run:
            with self.assertRaisesRegex(RuntimeError, r"terminated by SIGABRT \(signal 6\)"):
                frontend_train.run_command(["npm", "run", "build"], Path("/tmp"))

        environment = run.call_args.kwargs["env"]
        self.assertEqual("true", environment["CI"])
        self.assertEqual("false", environment["NG_CLI_ANALYTICS"])

    def test_train_owned_versions_include_train_and_captured_commit(self):
        revision = "a" * 40
        self.assertEqual(
            "1.0.3-dev.20260824.gaaaaaaaaaaaa.t1847",
            frontend_train.train_package_version("1.0.3-dev.old", VERSION, revision),
        )
        self.assertEqual(
            "2.9.3-dev.20260824.gaaaaaaaaaaaa.t1847.p4",
            frontend_train.wired_frontend_version("2.9.3-SNAPSHOT", VERSION, revision),
        )

    def test_a_train_package_does_not_outrank_a_later_dev_package(self):
        """The field after `dev` is the day, in a train version and an ordinary one alike.

        SemVer compares prerelease identifiers position by position and compares two
        numeric ones numerically. While a train version carried the day and the minute
        as one twelve-digit field, that field beat an ordinary version's eight-digit day
        whatever the date, so every train package outranked every later dev package of
        the same base version and a dev build kept resolving back to a release.
        """
        train = frontend_train.train_package_version("1.0.3-dev.old", VERSION, "a" * 40)
        train_day = train.split("-dev.", 1)[1].split(".", 1)[0]
        self.assertEqual(8, len(train_day), f"{train} must carry the day alone: {train_day}")
        self.assertTrue(train_day.isdigit())

        # An ordinary dev package from the following day, as a merge to develop publishes.
        later_day = "20260825"
        self.assertLess(int(train_day), int(later_day))
        for identifier in train.split("-dev.", 1)[1].split(".")[1:]:
            self.assertFalse(
                identifier.isdigit(),
                f"{identifier} in {train} is numeric and would be compared against a "
                "commit identifier rather than sorting below it",
            )

    def test_train_owned_versions_keep_a_leading_zero_minute_out_of_a_numeric_field(self):
        self.assertEqual(
            "1.0.5-dev.20260828.gaaaaaaaaaaaa.t0209",
            frontend_train.train_package_version(
                "1.0.5-dev.old", "2.9.3-dev.20260828.0209", "a" * 40,
            ),
        )

    def test_record_plan_enforces_model_to_cee_to_frontend_graph(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            state = root / "state"
            config_path = root / "config.json"

            model = workspace / "model"
            write(model / "package.json", {"version": MODEL_VERSION})
            write(model / "package-dist.json", {"name": MODEL_NAME, "version": MODEL_VERSION})
            model_sha = commit(model)

            cee = workspace / "cee"
            dependency_files(cee, "cedar-model-typescript-library", MODEL_NAME, MODEL_VERSION)
            cee_manifest = json.loads((cee / "package.json").read_text())
            cee_manifest["version"] = CEE_VERSION
            write(cee / "package.json", cee_manifest)
            cee_sha = commit(cee)

            app = workspace / "app"
            dependency_files(app, "cedar-embeddable-editor", CEE_NAME, CEE_VERSION)
            app_manifest = json.loads((app / "package.json").read_text())
            app_manifest.update({"name": "cedar-app", "version": "2.9.3-SNAPSHOT"})
            write(app / "package.json", app_manifest)
            app_sha = commit(app)

            tokens = workspace / 'tokens'
            write(tokens / 'package.json', {'name': '@org.metadatacenter/tokens', 'version': '0.1.0-dev.old'})
            tokens_sha = commit(tokens)

            config = {
                "registry": "https://registry.example/npm/",
                "retainedRegistry": "https://registry.example/retained/",
                "components": [{'id': 'tokens', 'repository': 'tokens',
                                'publishedName': '@org.metadatacenter/tokens',
                                'sourceManifest': 'package.json', 'stagedPackage': '.',
                                'distCommand': ['npm', 'run', 'build'], 'consumers': []}],
                "model": {"repository": "model", "sourceManifest": "package.json",
                          "publishedManifest": "package-dist.json"},
                "cee": {"repository": "cee", "sourceManifest": "package.json",
                        "sourceLock": "package-lock.json", "publishedName": CEE_NAME,
                        "modelDependency": "cedar-model-typescript-library"},
                "frontends": [{"id": "main", "image": "cedar-frontend-main",
                               "repository": "app", "packagePath": ".",
                               "npmVersionVariable": "CEDAR_APP_NPM_VERSION",
                               "ceeConsumer": {"manifest": "package.json",
                                               "lock": "package-lock.json"}}],
                "runtimePackages": [{
                    "name": "@webcomponents/webcomponentsjs",
                    "versionVariable": "CEDAR_WEB_COMPONENTS_NPM_VERSION",
                    "registry": "https://registry.npmjs.org/",
                }],
                "dockerCeeVersionVariable": "CEDAR_OPENVIEW_CEE_NPM_VERSION",
            }
            write(config_path, config)
            write(state / "trains" / f"{VERSION}.json", {
                "version": VERSION,
                "repositories": {"model": model_sha, "cee": cee_sha, "app": app_sha, 'tokens': tokens_sha},
                "frontendPackages": {"CEDAR_WEB_COMPONENTS_NPM_VERSION": "2.8.0"},
            })

            with patch.object(frontend_train, "registry_record") as registry:
                frontend_train.record_plan(argparse.Namespace(
                    config=config_path, version=VERSION, workspace=workspace, state=state,
                ))
            registry.assert_not_called()
            plan = frontend_train.load_json(state / "npm" / "trains" / f"{VERSION}.json")
            expected_model = frontend_train.train_package_version(
                MODEL_VERSION, VERSION, model_sha,
            )
            expected_cee = frontend_train.train_package_version(
                CEE_VERSION, VERSION, cee_sha,
            )
            self.assertEqual(expected_model, plan["cee"]["model"]["version"])
            self.assertEqual(expected_cee, plan["frontends"][0]["ceeVersion"])
            self.assertEqual(
                f"2.9.3-dev.20260824.g{app_sha[:12]}.t1847.p4",
                plan["dockerInputs"]["CEDAR_APP_NPM_VERSION"],
            )
            self.assertEqual(
                expected_cee, plan["dockerInputs"]["CEDAR_OPENVIEW_CEE_NPM_VERSION"]
            )
            self.assertEqual(model_sha, plan["model"]["revision"])
            self.assertEqual(cee_sha, plan["cee"]["revision"])
            self.assertEqual("https://registry.example/retained/", plan["retainedRegistry"])
            self.assertEqual(config["registry"].rstrip("/"),
                             plan["dockerInputs"]["CEDAR_NPM_REGISTRY"])
            self.assertEqual("train-owned", plan["model"]["publication"])
            self.assertEqual("train-owned", plan["cee"]["publication"])
            self.assertEqual(tokens_sha, plan['components'][0]['revision'])
            self.assertEqual(frontend_train.train_package_version('0.1.0', VERSION, tokens_sha),
                             plan['components'][0]['version'])
            self.assertEqual([{
                "name": "@webcomponents/webcomponentsjs",
                "version": "2.8.0",
                "registry": "https://registry.npmjs.org/",
            }], plan["runtimePackages"])

    def test_exact_alias_rejects_a_range(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root / "package.json", {"dependencies": {"cee": "^2.0.0"}})
            write(root / "package-lock.json", {"packages": {}})
            with self.assertRaisesRegex(RuntimeError, "must pin"):
                frontend_train.require_exact_alias(
                    root / "package.json", root / "package-lock.json",
                    "cee", CEE_NAME, CEE_VERSION,
                )

    def test_same_name_package_uses_exact_version_without_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            name = '@org.metadatacenter/tokens'
            dependency_files(root, name, name, '0.1.0-dev.train')
            frontend_train.require_exact_alias(root / 'package.json', root / 'package-lock.json',
                                               name, name, '0.1.0-dev.train')
            with patch.object(frontend_train, 'run_command') as run:
                frontend_train.install_exact_alias(root, name, name, '0.1.0-dev.train')
            self.assertIn(name + '@0.1.0-dev.train', run.call_args.args[0])

    def test_shared_component_wiring_checks_publication_before_advancing_dev_dependency(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            name = '@org.metadatacenter/tokens'
            dependency_files(root / 'app', name, name, '0.1.0-old')
            for filename in ('package.json', 'package-lock.json'):
                path = root / 'app' / filename
                path.write_text(path.read_text().replace('dependencies', 'devDependencies'))
            component = {'name': name, 'version': '0.1.0-new', 'consumers': [
                {'repository': 'app', 'dependency': name, 'manifest': 'package.json', 'lock': 'package-lock.json'}]}
            plan = {'registry': 'https://registry.example', 'components': [component]}
            args = argparse.Namespace(workspace=root)
            with patch.object(frontend_train, 'verify_record', side_effect=RuntimeError('missing producer')), \
                    patch.object(frontend_train, 'install_exact_alias') as install:
                with self.assertRaisesRegex(RuntimeError, 'missing producer'):
                    frontend_train.wire_components(args, plan, 'app')
                install.assert_not_called()
            def install(cwd, dependency, published, version):
                dependency_files(cwd, dependency, published, version)
                for filename in ('package.json', 'package-lock.json'):
                    path = cwd / filename
                    path.write_text(path.read_text().replace('dependencies', 'devDependencies'))
            with patch.object(frontend_train, 'verify_record'), \
                    patch.object(frontend_train, 'install_exact_alias', side_effect=install):
                self.assertEqual(['package.json', 'package-lock.json'],
                                 frontend_train.wire_components(args, plan, 'app'))

    def test_model_wiring_pins_the_train_model_in_an_application_and_never_in_cee(self):
        # An application that follows the model is verified against the model this train built,
        # so the release can pin that model wherever the train wired it. CEE is wired when it
        # publishes, and the release pins the public CEE in its place.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dependency = 'cedar-model-typescript-library'
            model = {'name': '@org.metadatacenter/cedar-model-typescript-library',
                     'version': '1.0.21-dev.train', 'repository': 'cedar-model-typescript-library'}
            dependency_files(root / 'app' / 'src', dependency, model['name'], '1.0.20-dev.old')
            config = {'cee': {'repository': 'cedar-embeddable-editor'}, 'components': [{
                'id': 'model', 'repository': 'cedar-model-typescript-library', 'consumers': [
                    {'repository': 'cedar-embeddable-editor', 'dependency': dependency,
                     'manifest': 'package.json', 'lock': 'package-lock.json'},
                    {'repository': 'app', 'dependency': dependency,
                     'manifest': 'src/package.json', 'lock': 'src/package-lock.json'}]}]}
            plan = {'registry': 'https://registry.example', 'model': model}
            args = argparse.Namespace(workspace=root)
            installs = []

            def install(cwd, name, published, version):
                installs.append((cwd, name, published, version))
                dependency_files(cwd, name, published, version)

            with patch.object(frontend_train, 'verify_record'), \
                    patch.object(frontend_train, 'install_exact_alias', side_effect=install):
                self.assertEqual(['src/package.json', 'src/package-lock.json'],
                                 frontend_train.wire_model(args, plan, 'app', config))
                self.assertEqual([], frontend_train.wire_model(
                    args, plan, 'cedar-embeddable-editor', config))
            self.assertEqual([(root / 'app' / 'src', dependency, model['name'],
                               '1.0.21-dev.train')], installs)

    def test_registry_verification_hashes_the_downloaded_tarball(self):
        tarball = b"immutable npm tarball"
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(tarball).digest()).decode()
        expected = {
            "name": "cedar-app", "version": "1.2.3", "repository": "app",
            "revision": "a" * 40,
        }
        with patch.object(frontend_train, "registry_record", return_value={
            "gitHead": "a" * 40,
            "dist": {"tarball": "https://registry.example/app.tgz", "integrity": integrity},
        }), patch.object(frontend_train, "fetch", return_value=tarball):
            verified = frontend_train.verify_record("https://registry.example/", expected)
        self.assertEqual(hashlib.sha256(tarball).hexdigest(), verified["tarballSha256"])

    def test_registry_verification_accepts_a_pinned_third_party_without_git_head(self):
        tarball = b"pinned third-party tarball"
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(tarball).digest()).decode()
        expected = {"name": "third-party", "version": "1.2.3"}
        with patch.object(frontend_train, "registry_record", return_value={
            "dist": {"tarball": "https://registry.example/third-party.tgz", "integrity": integrity},
        }), patch.object(frontend_train, "fetch", return_value=tarball):
            verified = frontend_train.verify_record("https://registry.example/", expected)
        self.assertEqual("1.2.3", verified["version"])
        self.assertNotIn("revision", verified)

    def test_frontend_verification_requires_and_hashes_the_vendored_shrinkwrap(self):
        with tempfile.TemporaryDirectory() as directory:
            archive_path = Path(directory) / "frontend.tgz"
            shrinkwrap = b'{"lockfileVersion":3}\n'
            content = Path(directory) / "npm-shrinkwrap.json"
            content.write_bytes(shrinkwrap)
            with tarfile.open(archive_path, "w:gz") as archive:
                archive.add(content, arcname="package/npm-shrinkwrap.json")
            tarball = archive_path.read_bytes()
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(tarball).digest()).decode()
        expected = {
            "name": "frontend", "version": "1.2.3", "revision": "a" * 40,
            "requiresShrinkwrap": True,
        }
        with patch.object(frontend_train, "registry_record", return_value={
            "gitHead": "a" * 40,
            "dist": {"tarball": "https://registry.example/frontend.tgz", "integrity": integrity},
        }), patch.object(frontend_train, "fetch", return_value=tarball):
            verified = frontend_train.verify_record("https://registry.example/", expected)
        self.assertEqual(hashlib.sha256(shrinkwrap).hexdigest(), verified["shrinkwrapSha256"])

        with tempfile.TemporaryDirectory() as directory:
            archive_path = Path(directory) / "frontend-without-lock.tgz"
            content = Path(directory) / "package.json"
            content.write_text('{}\n', encoding="utf-8")
            with tarfile.open(archive_path, "w:gz") as archive:
                archive.add(content, arcname="package/package.json")
            unlocked_tarball = archive_path.read_bytes()
        unlocked_integrity = "sha512-" + base64.b64encode(
            hashlib.sha512(unlocked_tarball).digest()
        ).decode()
        with patch.object(frontend_train, "registry_record", return_value={
            "gitHead": "a" * 40,
            "dist": {"tarball": "https://registry.example/frontend.tgz",
                     "integrity": unlocked_integrity},
        }), patch.object(frontend_train, "fetch", return_value=unlocked_tarball):
            with self.assertRaisesRegex(RuntimeError, "no readable npm-shrinkwrap"):
                frontend_train.verify_record("https://registry.example/", expected)

    def test_staged_shrinkwrap_preserves_graph_and_updates_package_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "package-lock.json"
            destination = root / "npm-shrinkwrap.json"
            write(source, {
                "name": "app",
                "version": "2.9.3-SNAPSHOT",
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "app", "version": "2.9.3-SNAPSHOT",
                         "dependencies": {"dependency": "^1.0.0"}},
                    "node_modules/dependency": {
                        "version": "1.2.3", "integrity": "sha512-pinned",
                    },
                },
            })
            subprocess.run([
                "node", str(Path(frontend_train.__file__).parent / "stage-npm-shrinkwrap.mjs"),
                str(source), str(destination), "app", VERSION,
            ], check=True)
            shrinkwrap = json.loads(destination.read_text(encoding="utf-8"))
            self.assertEqual(VERSION, shrinkwrap["version"])
            self.assertEqual(VERSION, shrinkwrap["packages"][""]["version"])
            self.assertEqual(
                "sha512-pinned",
                shrinkwrap["packages"]["node_modules/dependency"]["integrity"],
            )

    def test_npm_pack_includes_the_staged_shrinkwrap(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"npm_config_cache": str(Path(directory) / "npm-cache")}, clear=False,
        ):
            root = Path(directory)
            package = root / "package"
            package.mkdir()
            write(package / "package.json", {"name": "app", "version": VERSION})
            write(root / "package-lock.json", {
                "name": "app", "version": "2.9.3-SNAPSHOT", "lockfileVersion": 3,
                "packages": {"": {"name": "app", "version": "2.9.3-SNAPSHOT"}},
            })
            subprocess.run([
                "node", str(Path(frontend_train.__file__).parent / "stage-npm-shrinkwrap.mjs"),
                str(root / "package-lock.json"), str(package / "npm-shrinkwrap.json"),
                "app", VERSION,
            ], check=True)
            subprocess.run([
                "npm", "pack", str(package), "--pack-destination", str(root),
                "--ignore-scripts", "--loglevel=error",
            ], check=True, stdout=subprocess.DEVNULL)
            archive = next(root.glob("*.tgz"))
            with tarfile.open(archive, "r:gz") as stream:
                self.assertIn("package/npm-shrinkwrap.json", stream.getnames())

    def test_publish_source_archive_excludes_ignored_worktree_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root / "package.json", {"name": "app", "version": "1.0.0"})
            write(root / "package-lock.json", {
                "name": "app", "version": "1.0.0", "lockfileVersion": 3,
                "packages": {"": {"name": "app", "version": "1.0.0"}},
            })
            (root / ".gitignore").write_text("dist/\n", encoding="utf-8")
            committed = root / "src" / "committed.js"
            committed.parent.mkdir()
            committed.write_text("committed\n", encoding="utf-8")
            commit(root)
            ignored = root / "dist" / "polluted.js"
            ignored.parent.mkdir()
            ignored.write_text("ignored local artifact\n", encoding="utf-8")

            archive = root / "head.tar"
            with archive.open("wb") as output:
                subprocess.run(
                    ["git", "-C", str(root), "archive", "--format=tar", "HEAD"],
                    check=True, stdout=output,
                )
            with tarfile.open(archive) as stream:
                names = stream.getnames()
            self.assertIn("src/committed.js", names)
            self.assertNotIn("dist/polluted.js", names)

            publisher = (
                Path(frontend_train.__file__).parent / "publish-frontend-package.sh"
            ).read_text(encoding="utf-8")
            self.assertIn('git -C "${repo_dir}" archive --format=tar HEAD', publisher)
            self.assertIn('npm pack "${archived_package_dir}"', publisher)
            self.assertNotIn('npm pack "${package_dir}"', publisher)
            self.assertIn('CEDAR_TRAIN_PACKAGE_VERSION', publisher)
            self.assertIn('CEDAR_TRAIN_OVERLAY_PATHS', publisher)

    def test_package_stamp_updates_source_lock_and_published_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root / "package.json", {"name": "model", "version": "1.0.3-dev.old"})
            write(root / "package-lock.json", {
                "name": "model", "version": "1.0.3-dev.old",
                "packages": {"": {"name": "model", "version": "1.0.3-dev.old"}},
            })
            write(root / "package-dist.json", {
                "name": MODEL_NAME, "version": "1.0.3-dev.old",
            })
            version = "1.0.3-dev.20260824.1847.gaaaaaaaaaaaa"
            frontend_train.stamp_package_version(root, version, "package-dist.json")
            self.assertEqual(version, frontend_train.load_json(root / "package.json")["version"])
            lock = frontend_train.load_json(root / "package-lock.json")
            self.assertEqual(version, lock["version"])
            self.assertEqual(version, lock["packages"][""]["version"])
            self.assertEqual(
                version, frontend_train.load_json(root / "package-dist.json")["version"],
            )

    def test_model_publication_runs_its_gate_from_the_captured_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            state = root / "state"
            model = workspace / "model"
            model.mkdir(parents=True)
            write(model / "package.json", {"name": "model", "version": "1.0.3-dev.old"})
            write(model / "package-lock.json", {
                "name": "model", "version": "1.0.3-dev.old",
                "packages": {"": {"name": "model", "version": "1.0.3-dev.old"}},
            })
            write(model / "package-dist.json", {
                "name": MODEL_NAME, "version": "1.0.3-dev.old",
            })
            revision = commit(model)
            version = frontend_train.train_package_version("1.0.3-dev.old", VERSION, revision)
            write(state / "trains" / f"{VERSION}.json", {
                "version": VERSION, "repositories": {"model": revision},
            })
            write(state / "npm" / "trains" / f"{VERSION}.json", {
                "version": VERSION, "registry": "https://registry.example/",
                "model": {"name": MODEL_NAME, "version": version,
                          "repository": "model", "revision": revision},
            })
            commands = []

            def run(command, cwd, environment=None):
                commands.append(command)
                if command == ["npm", "run", "build"]:
                    write(cwd / "dist" / "package.json", {
                        "name": MODEL_NAME, "version": version,
                    })

            with (
                patch.object(frontend_train, "existing_verified_package", return_value=False),
                patch.object(frontend_train, "run_command", side_effect=run),
                patch.object(frontend_train, "verify_record", return_value={
                    "name": MODEL_NAME, "version": version,
                    "repository": "model", "revision": revision,
                    "tarballSha256": "a" * 64,
                }),
            ):
                frontend_train.publish_model(argparse.Namespace(
                    version=VERSION, workspace=workspace, state=state, config=verification_fixture(root),
                ))
            self.assertEqual(1, commands.count(["npm", "run", "build"]))
            self.assertEqual(1, commands.count(["npm", "run", "test:ci:prebuilt"]))
            self.assertNotIn(["npm", "run", "test:ci"], commands)
            self.assertLess(commands.index(["npm", "run", "build"]),
                            commands.index(["npm", "run", "test:ci:prebuilt"]))
            self.assertTrue(any(command[:3] == ["npm", "publish", "./dist"] for command in commands))
            completion = frontend_train.load_json(
                state / "npm" / "model" / "completed" / f"{VERSION}.json"
            )
            self.assertEqual(revision, completion["expected"]["revision"])

    def test_cee_publication_wires_train_model_and_runs_full_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            state = root / "state"
            cee = workspace / "cee"
            dependency_files(cee, "cedar-model-typescript-library", MODEL_NAME, "1.0.3-dev.old")
            package = frontend_train.load_json(cee / "package.json")
            package["version"] = "2.0.2-dev.old"
            write(cee / "package.json", package)
            visual = cee / "visual"
            dependency_files(
                visual, "cedar-model-typescript-library", MODEL_NAME, "1.0.3-dev.old",
            )
            revision = commit(cee)
            cee_version = frontend_train.train_package_version(
                "2.0.2-dev.old", VERSION, revision,
            )
            model = {
                "name": MODEL_NAME, "version": "1.0.3-dev.20260824.1847.gmodelmodel12",
                "repository": "model", "revision": "a" * 40,
            }
            expected = {
                "name": CEE_NAME, "version": cee_version,
                "repository": "cee", "revision": revision,
                "modelConsumers": [
                    {"manifest": "package.json", "lock": "package-lock.json"},
                    {"manifest": "visual/package.json", "lock": "visual/package-lock.json"},
                ],
            }
            write(state / "trains" / f"{VERSION}.json", {
                "version": VERSION, "repositories": {"cee": revision},
            })
            write(state / "npm" / "trains" / f"{VERSION}.json", {
                "version": VERSION, "sourceManifestSha256": "f" * 64,
                "registry": "https://registry.example/", "model": model, "cee": expected,
            })
            config_path = root / "config.json"
            write(config_path, {"cee": {
                "modelDependency": "cedar-model-typescript-library",
            }, "surfaces": [dict(repository='cee', directory='.', reactorName='cee',
                setup=[['npm', 'ci'], ['npm', '--prefix', 'harness', 'ci'],
                       ['npm', '--prefix', 'visual', 'ci']], verify=[['npm', 'run', 'test:ci']])]})
            commands = []

            def wire(directory, dependency, published, version):
                dependency_files(directory, dependency, published, version)

            def run(command, cwd, environment=None):
                commands.append(command)
                if command == ["npm", "run", "test:ci"]:
                    self.assertEqual(os.environ['PATH'], environment['PATH'])
                    self.assertEqual('4', environment['CEDAR_TEST_WORKERS'])
                    self.assertEqual('4', environment['VITEST_MAX_WORKERS'])
                    write(cwd / "dist-npm" / "cedar-embeddable-editor" / "package.json", {
                        "name": CEE_NAME, "version": cee_version,
                    })

            def verified(_registry, package):
                return {
                    "name": package["name"], "version": package["version"],
                    "repository": package["repository"], "revision": package["revision"],
                    "tarballSha256": "b" * 64,
                }

            with (
                patch.object(frontend_train, "existing_verified_package", return_value=False),
                patch.object(frontend_train, "install_exact_alias", side_effect=wire),
                patch.object(frontend_train, "run_command", side_effect=run),
                patch.object(frontend_train, "verify_record", side_effect=verified),
            ):
                frontend_train.publish_cee(argparse.Namespace(
                    config=config_path, version=VERSION, workspace=workspace, state=state,
                ))
            self.assertIn(["npm", "run", "test:ci"], commands)
            self.assertIn(["npm", "run", "audit:prod"], commands)
            self.assertTrue(any(command[:2] == ["npm", "publish"] for command in commands))
            for manifest in (cee / "package.json", visual / "package.json"):
                self.assertIn(model["version"], manifest.read_text(encoding="utf-8"))
            completion = frontend_train.load_json(
                state / "npm" / "cee" / "completed" / f"{VERSION}.json"
            )
            self.assertEqual(revision, completion["expected"]["revision"])

    def test_frontend_preparation_records_exact_cee_wiring_before_publish(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            state = root / "state"
            app = workspace / "app"
            dependency_files(app, "cedar-embeddable-editor", CEE_NAME, "2.0.2-dev.old")
            app_sha = commit(app)
            write(state / "trains" / f"{VERSION}.json", {
                "version": VERSION, "repositories": {"app": app_sha},
            })
            plan_path = state / "npm" / "trains" / f"{VERSION}.json"
            consumer = {
                "label": "main", "repository": "app", "revision": app_sha,
                "manifest": "package.json", "lock": "package-lock.json",
                "publishedFrontend": "main",
            }
            write(plan_path, {
                "version": VERSION, "registry": "https://registry.example/",
                "cee": {"name": CEE_NAME, "version": CEE_VERSION, "revision": "b" * 40},
                "ceeConsumers": [consumer],
                "frontends": [{"id": "main", "repository": "app", "packagePath": "."}],
            })

            def wire(directory, dependency, published, version):
                dependency_files(directory, dependency, published, version)

            with (
                patch.object(frontend_train, "verify_record"),
                patch.object(frontend_train, "install_exact_alias", side_effect=wire),
            ):
                args = argparse.Namespace(version=VERSION, workspace=workspace, state=state, config=verification_fixture(root))
                frontend_train.prepare_frontends(args)
                frontend_train.prepare_frontends(args)
            plan = frontend_train.load_json(plan_path)
            preparation = plan["frontendPreparation"]
            self.assertEqual(CEE_VERSION, preparation["ceeVersion"])
            self.assertEqual(
                ["package-lock.json", "package.json"], preparation["overlays"]["main"],
            )
            frontend_train.verify_frontend_preparation(plan, workspace)

    def test_frontend_preparation_rebuilds_a_consumer_that_bundles_cee(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            state = root / "state"
            repository = workspace / "bridging"
            source = repository / "src"
            dependency_files(source, "cedar-embeddable-editor", CEE_NAME, "2.0.2-dev.old")
            distribution = repository / "dist-package"
            write(distribution / "package.json", {
                "name": "bridging-dist", "version": "2.9.3-SNAPSHOT",
            })
            write(distribution / "package-lock.json", {
                "name": "bridging-dist", "version": "2.9.3-SNAPSHOT",
                "packages": {"": {"name": "bridging-dist", "version": "2.9.3-SNAPSHOT"}},
            })
            (distribution / "old.js").write_text("old bundle\n", encoding="utf-8")
            revision = commit(repository)
            write(state / "trains" / f"{VERSION}.json", {
                "version": VERSION, "repositories": {"bridging": revision},
            })
            plan_path = state / "npm" / "trains" / f"{VERSION}.json"
            consumer = {
                "label": "bridging", "repository": "bridging", "revision": revision,
                "manifest": "src/package.json", "lock": "src/package-lock.json",
                "publishedFrontend": "bridging",
            }
            write(plan_path, {
                "version": VERSION, "registry": "https://registry.example/",
                "cee": {"name": CEE_NAME, "version": CEE_VERSION, "revision": "b" * 40},
                "ceeConsumers": [consumer],
                "frontends": [{
                    "id": "bridging", "repository": "bridging",
                    "packagePath": "dist-package",
                    "preparedBuild": {
                        "directory": "src", "commands": [["npm", "run", "build"]],
                        "output": "src/build-output",
                    },
                }],
            })

            def wire(directory, dependency, published, version):
                dependency_files(directory, dependency, published, version)

            def build(command, cwd, environment=None):
                self.assertEqual(["npm", "run", "build"], command)
                output = cwd / "build-output"
                output.mkdir()
                (output / "main.js").write_text("new CEE bundle\n", encoding="utf-8")

            with (
                patch.object(frontend_train, "verify_record"),
                patch.object(frontend_train, "install_exact_alias", side_effect=wire),
                patch.object(frontend_train, "run_command", side_effect=build),
            ):
                frontend_train.prepare_frontends(argparse.Namespace(
                    version=VERSION, workspace=workspace, state=state, config=verification_fixture(root),
                ))
            self.assertFalse((distribution / "old.js").exists())
            self.assertEqual("new CEE bundle\n", (distribution / "main.js").read_text())
            self.assertTrue((distribution / "package.json").exists())
            preparation = frontend_train.load_json(plan_path)["frontendPreparation"]
            self.assertEqual(["dist-package"], preparation["overlays"]["bridging"])
            frontend_train.verify_frontend_preparation(
                frontend_train.load_json(plan_path), workspace,
            )

    def test_a_prepared_build_can_add_paths_to_a_package_that_is_its_repository(self):
        """A frontend whose package is the repository stages into it rather than over it.

        Replacing the package path would delete the repository, and the manifests the same run
        wires are inside it, so the built paths join the overlays instead of displacing them.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            state = root / "state"
            repository = workspace / "designer"
            dependency_files(repository, "cedar-embeddable-editor", CEE_NAME, "2.0.2-dev.old")
            revision = commit(repository)
            write(state / "trains" / f"{VERSION}.json", {
                "version": VERSION, "repositories": {"designer": revision},
            })
            plan_path = state / "npm" / "trains" / f"{VERSION}.json"
            write(plan_path, {
                "version": VERSION, "registry": "https://registry.example/",
                "cee": {"name": CEE_NAME, "version": CEE_VERSION, "revision": "b" * 40},
                "ceeConsumers": [{
                    "label": "designer", "repository": "designer", "revision": revision,
                    "manifest": "package.json", "lock": "package-lock.json",
                    "publishedFrontend": "designer",
                }],
                "frontends": [{
                    "id": "designer", "repository": "designer", "packagePath": ".",
                    "preparedBuild": {
                        "directory": ".",
                        "commands": [["npm", "run", "prepare:components"]],
                        "overlayPaths": ["app/components"],
                    },
                }],
            })

            def wire(directory, dependency, published, version):
                dependency_files(directory, dependency, published, version)

            def build(command, cwd, environment=None):
                self.assertEqual(["npm", "run", "prepare:components"], command)
                staged = cwd / "app" / "components"
                staged.mkdir(parents=True)
                (staged / "cedar-embeddable-editor.js").write_text("cee\n", encoding="utf-8")

            with (
                patch.object(frontend_train, "verify_record"),
                patch.object(frontend_train, "install_exact_alias", side_effect=wire),
                patch.object(frontend_train, "run_command", side_effect=build),
            ):
                frontend_train.prepare_frontends(argparse.Namespace(
                    version=VERSION, workspace=workspace, state=state, config=verification_fixture(root),
                ))

            # The wired manifests survive, and the built directory joins them.
            self.assertTrue((repository / "package.json").exists())
            preparation = frontend_train.load_json(plan_path)["frontendPreparation"]
            self.assertEqual(
                ["app/components", "package-lock.json", "package.json"],
                preparation["overlays"]["designer"])
            self.assertEqual(
                ["app/components"],
                [item["output"] for item in preparation["builds"]])

    def test_a_prepared_build_that_produces_no_overlay_path_refuses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            state = root / "state"
            repository = workspace / "designer"
            dependency_files(repository, "cedar-embeddable-editor", CEE_NAME, "2.0.2-dev.old")
            revision = commit(repository)
            write(state / "trains" / f"{VERSION}.json", {
                "version": VERSION, "repositories": {"designer": revision},
            })
            plan_path = state / "npm" / "trains" / f"{VERSION}.json"
            write(plan_path, {
                "version": VERSION, "registry": "https://registry.example/",
                "cee": {"name": CEE_NAME, "version": CEE_VERSION, "revision": "b" * 40},
                "ceeConsumers": [],
                "frontends": [{
                    "id": "designer", "repository": "designer", "packagePath": ".",
                    "preparedBuild": {
                        "directory": ".",
                        "commands": [["npm", "run", "prepare:components"]],
                        "overlayPaths": ["app/components"],
                    },
                }],
            })

            with (
                patch.object(frontend_train, "verify_record"),
                patch.object(frontend_train, "run_command"),
            ):
                with self.assertRaises(RuntimeError) as refused:
                    frontend_train.prepare_frontends(argparse.Namespace(
                        version=VERSION, workspace=workspace, state=state, config=verification_fixture(root),
                    ))
            self.assertIn("did not produce app/components", str(refused.exception))

    def test_workflow_exposes_model_cee_and_frontends_as_top_level_stages(self):
        workflow = (
            Path(frontend_train.__file__).parents[2]
            / ".github" / "workflows" / "build-train.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("  publish-model:", workflow)
        self.assertIn("  publish-cee:", workflow)
        self.assertIn("  publish-frontends:", workflow)
        self.assertIn("needs: [capture-source, publish-model]", workflow)
        self.assertIn("needs: [capture-source, publish-cee, publish-picker]", workflow)
        self.assertNotIn("  publish-npm:", workflow)

    def test_jobs_below_a_skippable_check_carry_explicit_status_conditions(self):
        # A check job skips when local CI already certified its browser shard.
        # GitHub then skips every descendant whose condition has no status
        # function, even when its direct parent ran, so each descendant must
        # state !cancelled() and test the result of every job it needs.
        workflow = (
            Path(frontend_train.__file__).parents[2]
            / ".github" / "workflows" / "build-train.yml"
        ).read_text(encoding="utf-8")
        jobs_text = workflow.split("\njobs:\n", 1)[1]
        needs, conditions = {}, {}
        for job in re.finditer(r"^  ([a-z0-9-]+):\n((?:(?:    .*)?\n)*)", jobs_text, re.M):
            name, body = job.group(1), job.group(2)
            declared = re.search(r"^    needs: (.*)$", body, re.M)
            needs[name] = (
                [item.strip() for item in declared.group(1).strip("[]").split(",")]
                if declared else []
            )
            condition = re.search(r"^    if: (.*)$", body, re.M)
            conditions[name] = condition.group(1) if condition else ""

        def ancestors(name):
            found = set()
            for parent in needs[name]:
                found |= {parent} | ancestors(parent)
            return found

        checks = {name for name in needs if name.startswith("check-")}
        self.assertTrue(checks)
        guarded = [name for name in needs if ancestors(name) & checks]
        self.assertIn("record-docker-plan", guarded)
        for name in guarded:
            with self.subTest(job=name):
                self.assertIn("!cancelled()", conditions[name])
                for parent in needs[name]:
                    self.assertIn(f"needs.{parent}.result", conditions[name])

    def test_completion_includes_verified_runtime_packages(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            plan = {
                "version": VERSION,
                "sourceManifestSha256": "a" * 64,
                "registry": "https://registry.example/npm/",
                "model": {"name": "model", "version": "1", "revision": "a" * 40},
                "cee": {"name": "cee", "version": "2", "revision": "b" * 40},
                "frontends": [{"name": "app", "version": "3", "revision": "c" * 40}],
                "runtimePackages": [{
                    "name": "runtime", "version": "4",
                    "registry": "https://registry.npmjs.org/",
                }],
                "dockerInputs": {},
            }
            write(state / "npm" / "trains" / f"{VERSION}.json", plan)

            def verified(registry, expected):
                return {"name": expected["name"], "version": expected["version"],
                        "tarballSha256": "d" * 64, "registryUsed": registry}

            with patch.object(frontend_train, "verify_record", side_effect=verified):
                frontend_train.complete(argparse.Namespace(version=VERSION, state=state))
            completion = frontend_train.load_json(
                state / "npm" / "completed" / f"{VERSION}.json"
            )
            runtime = next(item for item in completion["packages"] if item["name"] == "runtime")
            self.assertEqual("https://registry.npmjs.org/", runtime["registryUsed"])
            self.assertNotIn("retainedPackages", completion)

    RETAINED = "https://registry.example/retained/"

    def retention_plan(self, state):
        plan = {
            "version": VERSION,
            "sourceManifestSha256": "a" * 64,
            "registry": "https://registry.example/npm/",
            "retainedRegistry": self.RETAINED,
            "model": {"name": "model", "version": "1", "revision": "a" * 40},
            "cee": {"name": "cee", "version": "2", "revision": "b" * 40},
            "components": [{"name": "@org.metadatacenter/tokens", "version": "0.1.0-dev.t",
                            "repository": "tokens", "revision": "e" * 40}],
            "frontends": [{"name": "app", "version": "3", "revision": "c" * 40}],
            "dockerInputs": {},
        }
        write(state / "npm" / "trains" / f"{VERSION}.json", plan)

    @staticmethod
    def verified(content):
        def record(registry, expected):
            return {
                "name": expected["name"], "version": expected["version"],
                "integrity": integrity_of(content),
                "tarball": f"{registry}{expected['name']}.tgz",
                "tarballSha256": hashlib.sha256(content).hexdigest(),
                **{field: expected[field] for field in ("repository", "revision")
                   if field in expected},
            }
        return record

    def test_completion_copies_the_shared_components_and_their_model_into_the_retained_registry(self):
        content = b"tokens tarball"
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            self.retention_plan(state)
            published = []

            def publish(command, cwd, environment=None):
                published.append((command, Path(command[2]).read_bytes()))

            with patch.object(frontend_train, "verify_record", side_effect=self.verified(content)), \
                    patch.object(frontend_train, "registry_record", return_value=None), \
                    patch.object(frontend_train, "fetch", return_value=content), \
                    patch.object(frontend_train, "run_command", side_effect=publish):
                frontend_train.complete(argparse.Namespace(version=VERSION, state=state))

            # The model is copied because everything built against it pins it. CEE and the
            # frontends are not, because a release pins the public CEE and republishes frontends.
            self.assertEqual(2, len(published))
            commands = {Path(command[2]).name: command for command, _ in published}
            for command, uploaded in published:
                self.assertEqual(["npm", "publish"], command[:2])
                self.assertEqual(["--tag", "train", "--registry", self.RETAINED],
                                 command[3:7])
                self.assertEqual(content, uploaded)
            # The scope's own registry setting outranks --registry, so a scoped copy must override it.
            scoped = [command for command in commands.values()
                      if f"--@org.metadatacenter:registry={self.RETAINED}" in command]
            self.assertEqual(1, len(scoped))
            completion = frontend_train.load_json(
                state / "npm" / "completed" / f"{VERSION}.json")
            self.assertEqual(self.RETAINED, completion["retainedRegistry"])
            retained = {item["name"]: item for item in completion["retainedPackages"]}
            self.assertEqual({"@org.metadatacenter/tokens", "model"}, set(retained))
            tokens = retained["@org.metadatacenter/tokens"]
            self.assertEqual(f"{self.RETAINED}@org.metadatacenter/tokens.tgz", tokens["tarball"])
            self.assertEqual(integrity_of(content), tokens["integrity"])
            self.assertEqual("e" * 40, tokens["revision"])
            self.assertEqual("a" * 40, retained["model"]["revision"])

    def test_completion_retains_the_model_when_only_applications_follow_it(self):
        content = b"model tarball"
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            self.retention_plan(state)
            plan_path = state / "npm" / "trains" / f"{VERSION}.json"
            plan = frontend_train.load_json(plan_path)
            del plan["components"]
            write(plan_path, plan)
            with patch.object(frontend_train, "verify_record", side_effect=self.verified(content)), \
                    patch.object(frontend_train, "registry_record", return_value=None), \
                    patch.object(frontend_train, "fetch", return_value=content), \
                    patch.object(frontend_train, "run_command"):
                frontend_train.complete(argparse.Namespace(version=VERSION, state=state))
            completion = frontend_train.load_json(
                state / "npm" / "completed" / f"{VERSION}.json")
            self.assertEqual(["model"], [item["name"] for item in completion["retainedPackages"]])

    def test_completion_refuses_a_retained_copy_with_different_bytes(self):
        content = b"tokens tarball"
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            self.retention_plan(state)
            train_record = self.verified(content)

            def verify(registry, expected):
                if registry == self.RETAINED:
                    return train_record(registry, expected) | {"integrity": "sha512-other"}
                return train_record(registry, expected)

            with patch.object(frontend_train, "verify_record", side_effect=verify), \
                    patch.object(frontend_train, "registry_record", return_value={"present": True}), \
                    patch.object(frontend_train, "run_command") as run:
                with self.assertRaisesRegex(RuntimeError, "differs from the tarball the train"):
                    frontend_train.complete(argparse.Namespace(version=VERSION, state=state))
            run.assert_not_called()
            self.assertFalse((state / "npm" / "completed" / f"{VERSION}.json").exists())


def integrity_of(content):
    return "sha512-" + base64.b64encode(hashlib.sha512(content).digest()).decode()


if __name__ == "__main__":
    unittest.main()
