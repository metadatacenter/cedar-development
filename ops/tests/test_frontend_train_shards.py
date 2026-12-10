import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'build'))

import argparse
import copy
import json
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frontend_train as train
import frontend_train_shards as shards


class DistributedEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        config = self.root / 'config.json'
        config.write_text('{}')
        self.args = argparse.Namespace(version='2.9.3-dev.20260824.1847', config=config,
            workspace=self.root / 'workspace', state=self.root / 'state',
            artifact=self.root / 'artifact', results=self.root / 'results')
        self.plan = {'version': self.args.version, 'components': []}
        self.repo = self.args.workspace / shards.CED
        self.repo.mkdir(parents=True)
        (self.repo / 'bundle.js').write_text('tested bytes')
        (self.repo / 'node_modules').mkdir()
        (self.repo / 'node_modules' / 'ignored').write_text('do not transfer')

    def candidate(self):
        return shards.archive_candidate(self.args, self.plan, shards.CED,
            {'browser': ['a', 'b', 'c', 'd'], 'visual': ['v']})

    def evidence(self, receipt):
        for lane, tests in [('1', ['a']), ('2', ['b']), ('3', ['c']), ('4', ['d']), ('visual', ['v'])]:
            train.write_json(self.args.results / f'ced-{lane}.json', {
                **shards.identity(self.args, self.plan), 'archiveSha256': receipt['archiveSha256'],
                'lane': lane, 'tests': tests})

    def test_transfer_preserves_candidate_bytes_and_excludes_dependencies(self):
        receipt = self.candidate()
        (self.repo / 'bundle.js').write_text('changed')
        with patch.object(train, 'source_manifest', return_value=({}, b'')), patch.object(train, 'repository_root'):
            restored = shards.restore(self.args, self.plan, shards.CED)
        self.assertEqual(receipt, restored)
        self.assertEqual('tested bytes', (self.repo / 'bundle.js').read_text())
        import tarfile
        with tarfile.open(self.args.artifact / 'candidate.tar.gz') as archive:
            self.assertFalse(any('node_modules' in p for p in archive.getnames()))

    def test_changed_archive_or_inputs_refuse_before_extraction(self):
        self.candidate()
        with self.assertRaisesRegex(RuntimeError, 'different train inputs'):
            shards.restore(self.args, {**self.plan, 'changed': True}, shards.CED)
        archive = self.args.artifact / 'candidate.tar.gz'
        archive.write_bytes(archive.read_bytes() + b'tampered')
        with self.assertRaisesRegex(RuntimeError, 'checksum'):
            shards.restore(self.args, self.plan, shards.CED)

    def test_all_shards_and_visual_are_required_exactly_once(self):
        receipt = self.candidate()
        self.evidence(receipt)
        shards.require_results(self.args, self.plan, receipt)
        path = self.args.results / 'ced-3.json'
        data = train.load_json(path)
        for tests in ([], ['b'], ['c', 'extra']):
            train.write_json(path, {**data, 'tests': tests})
            with self.assertRaisesRegex(RuntimeError, 'coverage'):
                shards.require_results(self.args, self.plan, receipt)
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            shards.require_results(self.args, self.plan, receipt)

    def test_receipts_from_different_candidate_or_lane_are_rejected(self):
        receipt = self.candidate()
        self.evidence(receipt)
        path = self.args.results / 'ced-visual.json'
        data = train.load_json(path)
        for field in ('archiveSha256', 'planSha256', 'configSha256', 'lane'):
            train.write_json(path, {**data, field: 'wrong'})
            with self.assertRaisesRegex(RuntimeError, 'different candidate'):
                shards.require_results(self.args, self.plan, receipt)

    def test_appended_preparation_does_not_change_candidate_identity(self):
        self.assertEqual(shards.identity(self.args, self.plan), shards.identity(self.args,
            {**self.plan, 'frontendPreparation': {'preparedAt': 'later'}}))

    def test_inventory_retains_skipped_cases_and_browser_projects(self):
        report = {'suites': [{'specs': [{'id': 'same', 'tests': [
            {'projectName': 'chromium', 'status': 'skipped'},
            {'projectName': 'webkit', 'status': 'expected'}]}]}]}
        self.assertEqual(['same:chromium', 'same:webkit'], sorted(shards.test_inventory(report)))
        report['errors'] = [{'message': 'could not load test'}]
        with self.assertRaisesRegex(RuntimeError, 'errors'):
            shards.test_inventory(report)

    def test_workspace_restoration_uses_verified_artifact(self):
        root = self.args.workspace / shards.WORKSPACE
        (root / '.workspace-build').mkdir(parents=True)
        (root / '.workspace-build' / 'bundle.js').write_text('built')
        (root / 'app').mkdir(parents=True)
        (root / 'app' / 'index.html').write_text('tested')
        args = argparse.Namespace(
            **vars(self.args),
            verified_workspace=self.args.artifact,
            workspace_results=self.args.results,
        )
        receipt = {
            'data': {
                'workspaceSha256': shards._workspace_checksum(root),
                'result': [{'workspace': ['dist']}, []],
            }
        }
        with patch.object(shards, 'restore', return_value=receipt) as restore, \
             patch.object(shards, 'require_results') as results:
            result = shards.restore_workspace(args, self.plan)
            self.assertEqual([{'workspace': ['dist']}, []], result)
            self.assertEqual(self.args.artifact, restore.call_args.args[0].artifact)
            self.assertEqual(['1', '2', '3', '4'], results.call_args.args[-1])
            (root / 'app' / 'index.html').write_text('changed')
            with self.assertRaisesRegex(RuntimeError, 'differs from tested'):
                shards.restore_workspace(args, self.plan)

        (root / 'app' / 'index.html').write_text('tested')
        skipped_args = argparse.Namespace(
            **vars(args),
            skip_workspace_browser_tests=True,
        )
        skipped_receipt = {
            'data': {
                'workspaceSha256': shards._workspace_checksum(root),
                'browserSkippedCertifiedLocally': True,
                'result': [{'workspace': ['dist']}, []],
            }
        }
        with patch.object(shards, 'restore', return_value=skipped_receipt), \
             patch.object(shards, 'require_results') as results:
            self.assertEqual([{'workspace': ['dist']}, []], shards.restore_workspace(skipped_args, self.plan))
            results.assert_not_called()

    def test_workflow_requires_all_lanes_and_workspace_before_frontend_publication(self):
        workflow = (Path(__file__).resolve().parents[2] / '.github/workflows/build-train.yml').read_text()
        self.assertIn("lane: ['1', '2', '3', '4', visual]", workflow)
        self.assertIn(
            'needs: [capture-source, publish-cee, publish-picker, publish-ced, prepare-workspace, check-workspace, prepare-consumers, prepare-host, check-host]',
            workflow,
        )
        self.assertIn('--verified-workspace "$RUNNER_TEMP/workspace-prepared"', workflow)
        self.assertIn('pattern: ced-result-*', workflow)
        self.assertIn('needs: [capture-source, prepare-ced, check-ced]', workflow)
        self.assertIn('full_verify:', workflow)
        self.assertIn("skip_frontend_browser_tests == 'true'", workflow)

    def test_independent_matrix_covers_every_eligible_release_repository(self):
        config = train.load_json(train.DEFAULT_CONFIG)
        expected = shards.independent_consumers(config)
        workflow = (Path(__file__).resolve().parents[2] / '.github/workflows/build-train.yml').read_text()
        job = workflow.split('  prepare-consumers:', 1)[1].split('  publish-frontends:', 1)[0]
        import re
        actual = re.search(r'repository: \[(.*?)\]', job).group(1).split(', ')
        self.assertEqual(expected, sorted(actual))
        self.assertIn('needs: [capture-source, publish-cee, publish-picker]', job)
        self.assertNotIn('needs: publish-ced', job)
        self.assertIn('prepare-consumer --repository', job)
        self.assertIn("matrix.repository != 'cedar-content-distribution'", job)
        component = next(c for c in config['components'] if c['repository'] == shards.CED)
        component['consumers'].append({'repository': expected[0]})
        with self.assertRaisesRegex(RuntimeError, 'depends on CED'):
            shards.independent_consumers(config)

    def test_consumer_restoration_requires_complete_set_and_matching_identity(self):
        config = train.load_json(train.DEFAULT_CONFIG)
        surface = next(s for s in config['surfaces'] if s['id'] == 'content')
        config = {**config, 'surfaces': [{**surface, 'repository': 'consumer'}], 'components': []}
        root = self.args.workspace / 'consumer'
        root.mkdir()
        (root / 'tested.js').write_text('verified')
        self.args.verified_consumers = self.root / 'consumers'
        self.args.artifact = self.args.verified_consumers / 'consumer-consumer'
        self.args.verified_consumers.mkdir()
        with self.assertRaisesRegex(RuntimeError, 'Missing'):
            shards.restore_consumers(self.args, self.plan, config)
        shards.archive_candidate(self.args, self.plan, 'consumer', {'result': [{'app': ['dist']}, []]})
        with patch.object(train, 'source_manifest', return_value=({}, b'')), patch.object(train, 'repository_root'):
            result = shards.restore_consumers(self.args, self.plan, config)
            self.assertEqual({'consumer': [{'app': ['dist']}, []]}, result)
            with self.assertRaisesRegex(RuntimeError, 'different train inputs'):
                shards.restore_consumers(self.args, {**self.plan, 'changed': True}, config)
        (self.args.verified_consumers / 'extra').mkdir()
        with self.assertRaisesRegex(RuntimeError, 'unexpected'):
            shards.restore_consumers(self.args, self.plan, config)

    def test_consumer_receipt_is_written_only_after_complete_repository_gate(self):
        self.args.repository = 'consumer'
        with patch.object(shards, 'context', return_value=(self.plan, {}, {})), \
             patch.object(shards, 'independent_consumers', return_value=['consumer']), \
             patch.object(train, 'repository_root', return_value=(self.repo, 'revision')), \
             patch.object(train, 'assert_clean_repository'), \
             patch.object(train, 'prepare_repository', side_effect=RuntimeError('browser failed')), \
             patch.object(shards, 'archive_candidate') as archive:
            with self.assertRaisesRegex(RuntimeError, 'browser failed'):
                shards.prepare_consumer(self.args)
            archive.assert_not_called()

    def test_host_preparation_moves_only_browser_command_to_shards(self):
        config = train.load_json(train.DEFAULT_CONFIG)
        before = copy.deepcopy(config)
        prepared = shards.host_preparation_config(config)
        self.assertEqual(before, config)
        browser = ['env', 'CEDAR_REQUIRE_SHARED_EDITORS=1', 'npm', 'run', 'test:browser']
        install = shards.host_browser_install(config)
        original = train.frontend_inventory.commands(config, shards.HOST)
        moved = train.frontend_inventory.commands(prepared, shards.HOST)
        self.assertEqual([c for c in original if c not in (browser, install)], moved)
        self.assertEqual((browser, {'CEDAR_REQUIRE_SHARED_EDITORS': '1'}),
                         shards.host_browser_command(config))
        row = next(s for s in config['surfaces'] if s['repository'] == shards.HOST)
        index = row['verify'].index(browser)
        for changed in ([], [browser, browser], [['env', '-i', 'npm', 'run', 'test:browser']],
                        [['npx', 'npm', 'run', 'test:browser']]):
            recipe = copy.deepcopy(row['verify'])
            recipe[index:index + 1] = changed
            altered = copy.deepcopy(config)
            next(s for s in altered['surfaces'] if s['repository'] == shards.HOST)['verify'] = recipe
            with self.subTest(changed=changed), self.assertRaisesRegex(RuntimeError, 'recipe changed'):
                shards.host_preparation_config(altered)

    def test_host_shards_run_the_browser_suite_with_the_recipe_variables(self):
        # The reactor runs the host's browser suite with CEDAR_REQUIRE_SHARED_EDITORS=1, so the
        # shared-editors spec cannot be left out. The shards replace that command in a train and
        # must run, and list, the suite with the same variable.
        config = train.load_json(train.DEFAULT_CONFIG)
        self.args.lane = '2'
        root = self.args.workspace / shards.HOST
        (root / 'app').mkdir(parents=True)
        (root / 'browser').mkdir()
        receipt = {'archiveSha256': 'x', 'data': {'appSha256': train.path_sha256(root / 'app')}}
        commands = []
        def run(command, directory, env):
            commands.append((command, env.get('CEDAR_REQUIRE_SHARED_EDITORS')))
            if '--config=train-report.config.mjs' in command:
                (root / 'browser/train-report.json').write_text(json.dumps({'suites': [
                    {'specs': [{'id': 's', 'tests': [{'projectName': 'chromium', 'status': 'expected'}]}]}]}))
        listed = []
        def inventory(directory, env, folder, extra=()):
            listed.append(env.get('CEDAR_REQUIRE_SHARED_EDITORS'))
            return ['s:chromium']
        with patch.object(shards, 'context', return_value=(self.plan, {}, config)), \
             patch.object(shards, 'restore', return_value=receipt), \
             patch.object(shards, 'environment', return_value={'CI': '1'}), \
             patch.object(shards, 'inventory', side_effect=inventory), \
             patch.object(train, 'run_command', side_effect=run):
            shards.check_host(self.args)
        test = [env for command, env in commands if '--config=train-report.config.mjs' in command]
        self.assertEqual(['1'], test)
        self.assertEqual(['1'], listed)

    def test_host_shards_install_the_browsers_the_host_setup_declares(self):
        # The shards installed Chromium alone after the host's suite gained Firefox and WebKit,
        # and three of four failed to launch a browser in train 2.9.36-dev.20261113.2215.
        config = train.load_json(train.DEFAULT_CONFIG)
        row = next(s for s in config['surfaces'] if s['repository'] == shards.HOST)
        install = shards.host_browser_install(config)
        self.assertIn(install, row['setup'])
        self.assertEqual(['install', '--with-deps', 'chromium', 'firefox', 'webkit'], install[1:])
        row['setup'] = [c for c in row['setup'] if c != install]
        with self.assertRaisesRegex(RuntimeError, 'exactly one Playwright browser install'):
            shards.host_browser_install(config)

    def test_host_coverage_rejects_omissions_duplicates_and_foreign_candidates(self):
        receipt = self.candidate()
        receipt['data']['visual'] = []
        for lane, case in zip(['1', '2', '3', '4'], ['a', 'b', 'c', 'd']):
            train.write_json(self.args.results / f'host-{lane}.json', {
                **shards.identity(self.args, self.plan), 'archiveSha256': receipt['archiveSha256'],
                'lane': lane, 'tests': [case]})
        lanes = ['1', '2', '3', '4']
        shards.require_results(self.args, self.plan, receipt, 'host', lanes)
        path = self.args.results / 'host-4.json'
        data = train.load_json(path)
        for changed in ({'tests': []}, {'tests': ['a']}, {'archiveSha256': 'foreign'}):
            train.write_json(path, {**data, **changed})
            with self.assertRaises(RuntimeError):
                shards.require_results(self.args, self.plan, receipt, 'host', lanes)
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            shards.require_results(self.args, self.plan, receipt, 'host', lanes)

    def test_host_restoration_requires_shards_and_unchanged_app(self):
        root = self.args.workspace / shards.HOST / 'app'
        root.mkdir(parents=True)
        (root / 'index.html').write_text('tested')
        self.args.verified_host = self.args.artifact
        self.args.host_results = self.args.results
        receipt = {'data': {'appSha256': train.path_sha256(root), 'result': [{}, []]}}
        with patch.object(shards, 'restore', return_value=receipt), \
             patch.object(shards, 'require_results') as results:
            self.assertEqual([{}, []], shards.restore_host(self.args, self.plan))
            self.assertEqual(['1', '2', '3', '4'], results.call_args.args[-1])
            (root / 'index.html').write_text('changed')
            with self.assertRaisesRegex(RuntimeError, 'differs from tested'):
                shards.restore_host(self.args, self.plan)

    def test_host_workflow_joins_shards_before_assembling_frontends(self):
        workflow = (Path(__file__).resolve().parents[2] / '.github/workflows/build-train.yml').read_text()
        host = workflow.split('  check-host:', 1)[1].split('  publish-frontends:', 1)[0]
        self.assertIn('needs: [capture-source, prepare-host]', host)
        self.assertIn("lane: ['1', '2', '3', '4']", host)
        publish = workflow.split('  publish-frontends:', 1)[1].split('  record-backend-plan:', 1)[0]
        self.assertIn('check-host]', publish)
        self.assertIn('pattern: host-result-*', publish)
        self.assertIn('--verified-host', publish)
        self.assertNotIn('playwright', publish)

    def test_skip_browser_certification_is_fail_closed(self):
        root = self.args.workspace / shards.HOST / 'app'
        root.mkdir(parents=True)
        (root / 'index.html').write_text('built')
        self.args.verified_host = self.args.artifact
        self.args.host_results = self.args.results
        # Missing receipt flag still demands shards even when --skip-browser-tests is passed.
        self.args.skip_browser_tests = True
        receipt = {'data': {'appSha256': train.path_sha256(root), 'result': [{}, []]}}
        with patch.object(shards, 'restore', return_value=receipt), \
             patch.object(shards, 'require_results') as results:
            shards.restore_host(self.args, self.plan)
            results.assert_called_once()
        # Both flag AND receipt marker allow skipping shards while still checking app hash.
        receipt['data']['browserSkippedCertifiedLocally'] = True
        with patch.object(shards, 'restore', return_value=receipt), \
             patch.object(shards, 'require_results') as results:
            self.assertEqual([{}, []], shards.restore_host(self.args, self.plan))
            results.assert_not_called()
        # Without --skip-browser-tests, receipt marker alone cannot bypass shards.
        self.args.skip_browser_tests = False
        with patch.object(shards, 'restore', return_value=receipt), \
             patch.object(shards, 'require_results') as results:
            shards.restore_host(self.args, self.plan)
            results.assert_called_once()

    def test_prepare_ced_is_decoupled_from_cee_and_picker_publication(self):
        workflow = (Path(__file__).resolve().parents[2] / '.github/workflows/build-train.yml').read_text()
        prep = workflow.split('  prepare-ced:', 1)[1].split('  check-ced:', 1)[0]
        self.assertIn('needs: [capture-source, publish-model]', prep)
        check = workflow.split('  check-ced:', 1)[1].split('  publish-ced:', 1)[0]
        self.assertIn('needs: [capture-source, prepare-ced, publish-cee, publish-picker]', check)

    def test_cee_requires_all_four_shards_including_declared_skips(self):
        receipt = self.candidate()
        receipt['data']['visual'] = []
        for lane, case in zip(['1', '2', '3', '4'], ['a', 'b', 'c', 'd']):
            train.write_json(self.args.results / f'cee-{lane}.json', {
                **shards.identity(self.args, self.plan), 'archiveSha256': receipt['archiveSha256'],
                'lane': lane, 'tests': [case]})
        shards.require_results(self.args, self.plan, receipt, 'cee', ['1', '2', '3', '4'])
        (self.args.results / 'cee-4.json').unlink()
        with self.assertRaises(FileNotFoundError):
            shards.require_results(self.args, self.plan, receipt, 'cee', ['1', '2', '3', '4'])

    def test_cee_publication_waits_for_shards(self):
        workflow = (Path(__file__).resolve().parents[2] / '.github/workflows/build-train.yml').read_text()
        publish = workflow.split('  publish-cee:', 1)[1].split('  publish-picker:', 1)[0]
        self.assertIn('needs: [capture-source, prepare-cee, check-cee]', publish)
        self.assertIn('pattern: cee-result-*', publish)
        self.assertIn('frontend_train_shards.py publish-cee', publish)

    def test_workspace_shards_and_per_repo_skip_flags_are_fail_closed(self):
        root = self.args.workspace / shards.WORKSPACE
        (root / '.workspace-build').mkdir(parents=True)
        (root / 'app').mkdir(parents=True)
        (root / '.workspace-build' / 'index.html').write_text('built')
        (root / 'app' / 'logo.png').write_text('img')
        self.args.verified_workspace = self.args.artifact
        self.args.workspace_results = self.args.results
        receipt = {
            'data': {
                'workspaceSha256': shards._workspace_checksum(root),
                'result': [{}, []],
                'browserSkippedCertifiedLocally': True,
            }
        }
        self.args.skip_browser_tests = False
        self.args.skip_workspace_browser_tests = True
        with patch.object(shards, 'restore', return_value=receipt), \
             patch.object(shards, 'require_results') as results:
            self.assertEqual([{}, []], shards.restore_workspace(self.args, self.plan))
            results.assert_not_called()

        # When skip flag is explicitly False, even with receipt marker, shards are required.
        self.args.skip_workspace_browser_tests = False
        with patch.object(shards, 'restore', return_value=receipt), \
             patch.object(shards, 'require_results') as results:
            shards.restore_workspace(self.args, self.plan)
            results.assert_called_once()

        workflow = (Path(__file__).resolve().parents[2] / '.github/workflows/build-train.yml').read_text()
        self.assertIn('frontend_skip_repos:', workflow)
        # GitHub drops a job output holding a secret's value, and the Nexus username occurs in
        # every repository name, so the map's keys and every lookup of it drop the prefix.
        self.assertIn('k.removeprefix("cedar-")', workflow)
        self.assertNotRegex(workflow, r"frontend_skip_repos\)\['cedar-")
        self.assertIn('frontend_skip_repos contains the Nexus username', workflow)
        self.assertIn('  check-workspace:', workflow)
        self.assertIn('check-workspace --lane', workflow)
        self.assertIn('pattern: workspace-result-*', workflow)
