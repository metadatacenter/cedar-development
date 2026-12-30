import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TESTING = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTING))
import cedar_stack_rehearsal as rehearsal  # noqa: E402

PLAN = {'versions': {'3.0.12': ['c'], '3.0.9': ['a'], '3.0.11': ['b']}}


class StackRehearsalTest(unittest.TestCase):
    def test_refuses_a_host_that_is_not_marked_disposable(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory)/'marker'
            for platform, present in (('linux', False), ('darwin', True)):
                marker.touch() if present else marker.unlink(missing_ok=True)
                with self.assertRaisesRegex(ValueError, 'disposable_docker_host'):
                    rehearsal.require_disposable(marker, platform)
            rehearsal.require_disposable(marker, 'linux')

    def test_starts_from_the_newest_train_of_the_release_before(self):
        trains = ['3.0.10-dev.20261101.0100', '3.0.11-dev.20261222.0404', '3.0.11-dev.20261201.0900', '3.0.12-dev.20261223.0100',
                  '3.0.12-dev.20261224.1049']
        self.assertEqual(rehearsal.previous_release('3.0.12-dev.20261224.1049', trains), '3.0.11-dev.20261222.0404')
        self.assertEqual(rehearsal.previous_release('3.0.13-dev.20270101.0100', trains), '3.0.12-dev.20261224.1049')
        with self.assertRaisesRegex(ValueError, 'No completed train precedes'):
            rehearsal.previous_release('3.0.10-dev.20261101.0100', trains)

    def test_runs_each_migration_after_the_source_up_to_the_target_in_version_order(self):
        between = lambda source, target: rehearsal.migrations_between(f'{source}-dev.20261201.0100', f'{target}-dev.20261224.0100', PLAN)
        self.assertEqual(between('3.0.8', '3.0.12'), ['a', 'b', 'c'])
        self.assertEqual(between('3.0.11', '3.0.12'), ['c'])
        self.assertEqual(between('3.0.12', '3.0.13'), [])

    def test_a_stack_needs_every_image_except_the_ones_only_a_build_uses(self):
        images = [{'image': name, 'reference': f'registry/{name}:1'} for name in
                  ('cedar-java', 'cedar-microservice', 'cedar-infra-mongo', 'cedar-server-user', 'cedar-frontend-main')]
        self.assertEqual(rehearsal.stack_images({'images': images}),
                         ['registry/cedar-infra-mongo:1', 'registry/cedar-server-user:1', 'registry/cedar-frontend-main:1'])

    def test_a_step_whose_script_reports_failures_is_not_recorded_as_passed(self):
        # A rehearsal points the environment at its installation, which no other test may see.
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ):
            root = Path(directory)
            run = rehearsal.Rehearsal(root, root, root/'output')
            for value in (None, 0, 1):
                run.step(str(value), lambda: value)
            with self.assertRaises(RuntimeError):
                run.step('raises', lambda: (_ for _ in ()).throw(RuntimeError('stopped')))
            recorded = json.loads((root/'output/rehearsal.json').read_text())['steps']
        self.assertEqual([step['status'] for step in recorded], ['passed', 'passed', 'failed', 'failed'])

    def recorded(self, local=None, search=0):
        """The commands a search rehearsal gives cedarcli, and its findings."""
        commands = []
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ):
            root = Path(directory)
            run = rehearsal.Rehearsal(root, root, root/'output', local)
            run.install = lambda train: commands.append(('install', train))
            run.build_images = lambda train: commands.append(('build', train))
            run.published = lambda train: [f'registry/cedar-infra-mongo:{train}']
            run.cedarcli = lambda *arguments, check=True: commands.append(arguments) or (search if arguments[0] == 'test' else 0)
            with mock.patch.object(rehearsal, 'pull_published', lambda references: commands.append(('pull', *references))):
                run.search('train-1')
            return commands, run.report, os.environ['CEDAR_IMAGE_PREFIX']

    def test_searches_the_empty_stack_of_a_train_without_a_marker(self):
        commands, report, prefix = self.recorded()
        self.assertEqual([command[0] for command in commands], ['install', 'pull', 'docker', 'test'])
        self.assertEqual(commands[1], ('pull', 'registry/cedar-infra-mongo:train-1'))
        self.assertEqual(commands[2][:6], ('docker', 'start', 'all', '--train=train-1', '--pull', 'never'))
        self.assertEqual(commands[3][:4], ('test', 'search', '--live', '--isolated'))
        self.assertEqual((report['findings'], report['target'], prefix), ([], 'train-1', rehearsal.IMAGE_PREFIX))

    def test_a_local_search_builds_its_images_and_never_pulls_the_backend(self):
        commands, report, prefix = self.recorded(local=Path('/work/local'))
        self.assertEqual([command[0] for command in commands], ['install', 'build', 'docker', 'test'])
        self.assertEqual(commands[2][:6], ('docker', 'start', 'all', '--local', '--pull', 'never'))
        self.assertEqual((report['target'], report['frontends'], prefix), ('local checkouts', 'train-1', rehearsal.LOCAL_IMAGE_PREFIX))

    def test_harness_dockerfile_prefers_installed_trains_dockerfile_when_complete(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ):
            root = Path(directory)
            run = rehearsal.Rehearsal(root, root, root/'output')
            # Without an installed Dockerfile, fall back to the controller checkout.
            self.assertEqual(run.harness_dockerfile(), rehearsal.CONTROLLER/'ops/build/acceptance-harness.Dockerfile')
            build_dir = run.home/'cedar-development/ops/build'
            build_dir.mkdir(parents=True)
            installed = build_dir/'acceptance-harness.Dockerfile'
            installed.write_text('FROM mcr.microsoft.com/playwright:v1.66.0-noble\n')
            # Without schemathesis lock beside it, still fall back.
            self.assertEqual(run.harness_dockerfile(), rehearsal.CONTROLLER/'ops/build/acceptance-harness.Dockerfile')
            (build_dir/rehearsal.acceptance_harness.SCHEMATHESIS_LOCK).write_text('# lock\n')
            self.assertEqual(run.harness_dockerfile(), installed)

    def test_prefers_native_manifest_and_falls_back_to_amd64_for_single_arch_trains(self):
        ok = mock.Mock(returncode=0, stdout='', stderr='')
        no_manifest = mock.Mock(returncode=1, stdout='', stderr='no matching manifest for linux/arm64/v8 in the manifest list entries')

        def fake_pull(cmd, **_kwargs):
            if cmd == ['docker', 'pull', '--quiet', 'legacy']:
                return no_manifest
            return ok

        with mock.patch.object(rehearsal.acceptance_harness, 'docker_exists', lambda reference: reference == 'held'), \
                mock.patch.object(rehearsal.subprocess, 'run', side_effect=fake_pull) as run:
            rehearsal.pull_published(['held', 'multi', 'legacy'])
        self.assertCountEqual(run.call_args_list, [
            mock.call(['docker', 'pull', '--quiet', 'multi'], capture_output=True, text=True),
            mock.call(['docker', 'pull', '--quiet', 'legacy'], capture_output=True, text=True),
            mock.call(['docker', 'pull', '--quiet', '--platform', 'linux/amd64', 'legacy'], check=True),
        ])

    def test_a_failed_search_is_a_finding(self):
        self.assertEqual(len(self.recorded(search=1)[1]['findings']), 1)

    def test_only_a_search_runs_local_images(self):
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            rehearsal.main(['faults', '--root', '/none', '--state', '/none', '--output', '/none', '--local', '/none'])

    def test_reports_only_settings_the_installation_lacks(self):
        installed = 'export CEDAR_HOST=example.org\n#export CEDAR_NEW=1\n'
        template = 'export CEDAR_HOST=metadatacenter.orgx\nexport CEDAR_NEW="a b"\n'
        self.assertEqual(rehearsal.missing_settings(installed, template), {'CEDAR_NEW': '"a b"'})

    def test_an_error_in_the_output_fails_a_migration_that_exits_with_0(self):
        failure = lambda code, output: rehearsal.migration_failure({'returncode': code, 'output': output})
        self.assertIsNone(failure(0, 'INFO moved\n0 errors'))
        self.assertIn('could not be moved', failure(0, 'INFO start\nERROR category could not be moved\n'))
        self.assertEqual(failure(3, ''), 'exit status 3')

    def test_every_migration_names_a_section_of_the_deployment_runbook(self):
        runbook = (TESTING.parent/'PROD-DEPLOY-RUNBOOK.md').read_text()
        for version, steps in json.loads(rehearsal.MIGRATIONS.read_text())['versions'].items():
            for step in steps:
                with self.subTest(version=version, command=step['command']):
                    self.assertRegex(runbook, rf"(?m)^#+ {step['runbook']}$")
                    self.assertIn(step['command'][0], runbook)

    def test_raises_the_benchmark_memory_limits_and_keeps_the_other_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            before = {'cedar-infrastructure': {'neo4j': {'mem_limit': '1536m', 'environment': {'A': 'b'}}, 'keycloak': {'mem_limit': '1024m'}},
                      'cedar-microservices': {'server-worker': {'mem_limit': '768m'}}}
            paths = {part: home/'cedar-docker-deploy'/part/'docker-compose.override.yml' for part in before}
            for part, services in before.items():
                paths[part].parent.mkdir(parents=True)
                paths[part].write_text(json.dumps({'services': services}))
            rehearsal.raise_memory_limits(home)
            infrastructure, services = (json.loads(paths[part].read_text())['services'] for part in before)
            self.assertEqual(infrastructure, {'neo4j': {'mem_limit': '3g', 'environment': {'A': 'b'}}, 'keycloak': {'mem_limit': '1024m'}})
            self.assertEqual(services, {'server-worker': {'mem_limit': '1g'}})


if __name__ == '__main__':
    unittest.main()
