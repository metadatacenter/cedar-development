import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'build'))

import copy
import json
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import frontend_inventory


class FrontendInventoryTest(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((Path(__file__).resolve().parents[1] / 'build/frontend-train.json').read_text())

    def test_current_graph_is_completely_covered(self):
        self.assertEqual(15, len(frontend_inventory.validate(self.config)))

    def test_new_component_or_consumer_requires_verification(self):
        for item in ({'id':'new', 'repository':'new-component', 'consumers':[]},
                     {'id':'new', 'repository':'cedar-design-tokens', 'consumers':[
                         {'repository':'new-app', 'manifest':'ui/package.json'}]}):
            config = copy.deepcopy(self.config)
            config['components'].append(item)
            with self.assertRaisesRegex(ValueError, 'coverage missing'):
                frontend_inventory.validate(config)

    def test_missing_checks_require_an_explicit_reason(self):
        self.config['surfaces'][0]['verify'] = []
        with self.assertRaisesRegex(ValueError, 'neither verification nor an exemption'):
            frontend_inventory.validate(self.config)
        self.config['surfaces'][0]['verificationExemption'] = 'No executable source'
        frontend_inventory.validate(self.config)

    def test_exemptions_must_be_written_reasons_not_truthy_placeholders(self):
        self.config['surfaces'][0]['verify'] = []
        for value in (None, True, 1, [], '  '):
            self.config['surfaces'][0]['verificationExemption'] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'neither verification nor an exemption'):
                frontend_inventory.validate(self.config)

    def test_duplicates_and_unsafe_paths_fail(self):
        self.config['surfaces'].append(copy.deepcopy(self.config['surfaces'][0]))
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            frontend_inventory.validate(self.config)
        self.config['surfaces'].pop()
        self.config['surfaces'][0]['directory']='../outside'
        with self.assertRaisesRegex(ValueError, 'unsafe'):
            frontend_inventory.validate(self.config)

    def test_a_package_phase_runs_between_setup_and_verification(self):
        commands = frontend_inventory.commands(self.config, 'cedar-embeddable-editor')
        package = commands.index(['npm', 'run', 'package:npm:prebuilt'])
        self.assertLess(commands.index(['npm', '--prefix', 'visual', 'ci']), commands.index(['npm', 'run', 'build:production']))
        self.assertLess(commands.index(['npm', 'run', 'build:production']), package)
        self.assertEqual([['npm', 'run', 'test:ci:prebuilt']], commands[package + 1:])

    def test_package_commands_are_validated_like_the_others(self):
        row = next(r for r in self.config['surfaces'] if r['repository'] == 'cedar-embeddable-editor')
        for value in ([[]], [['npm', '']], 'npm run build'):
            row['package'] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'invalid package commands'):
                frontend_inventory.validate(self.config)

    def test_split_apps_build_before_their_browser_checks(self):
        for repository in ('cedar-monitoring', 'cedar-bridging', 'cedar-openview'):
            with self.subTest(repository=repository):
                commands = frontend_inventory.commands(self.config, repository, repository + '-src')
                built = commands.index(['npm', 'run', 'build'])
                self.assertLess(commands.index(['npm', '--prefix', '../browser', 'ci']), built)
                self.assertLess(commands.index(['../browser/node_modules/.bin/playwright', 'install', '--with-deps',
                                                'chromium', 'firefox', 'webkit']), built)
                self.assertLess(built, commands.index(['npm', '--prefix', '../browser', 'test']))

    def test_reusing_output_requires_its_build_command_in_the_full_gate(self):
        item = next(f for f in self.config['frontends'] if f['id'] == 'openview')
        frontend_inventory.validate(self.config)
        row = next(s for s in self.config['surfaces'] if s['id'] == 'openview')
        row['verify'].remove(item['preparedBuild']['verifiedBuildCommand'])
        with self.assertRaisesRegex(ValueError, 'verified production build'):
            frontend_inventory.validate(self.config)

    def test_designer_packages_both_generated_component_and_host_assets(self):
        item = next(f for f in self.config['frontends'] if f['id'] == 'designer')
        self.assertEqual(['app/components', 'app/host'], item['preparedBuild']['overlayPaths'])

    def test_page_payload_checks_run_after_build_and_browser_verification(self):
        for row in frontend_inventory.surfaces(self.config):
            if 'payloadBudget' not in row:
                continue
            commands = frontend_inventory.commands(self.config, row['repository'], row['directory'])
            self.assertEqual(['--surface', row['id'], '--root', '.'], commands[-1][-4:])
            self.assertEqual('frontend_payload.py', Path(commands[-1][1]).name)
            self.assertIn(['npm', 'run', 'build'], commands[:-1])

    def test_workspace_checks_the_built_ui_in_the_visual_container(self):
        commands = frontend_inventory.commands(self.config, 'cedar-workspace')
        built = commands.index(['npm', 'run', 'build'])
        self.assertLess(commands.index(['npm', 'test']), built)
        self.assertLess(built, commands.index(['npm', 'run', 'test:visual']))

    def test_workspace_measures_both_components_it_serves(self):
        row = next(s for s in self.config['surfaces'] if s['id'] == 'workspace')
        self.assertIn('third_party_components', row['payloadBudget']['extraRoots'])
        commands = frontend_inventory.commands(self.config, 'cedar-workspace')
        for copied in (['npm', 'run', 'copy:cee'], ['node', 'tools/workspace.mjs', 'copy-cevcd']):
            with self.subTest(command=copied):
                self.assertLess(commands.index(copied), commands.index(['npm', 'run', 'test:visual']))

    def test_designer_installs_all_three_engines_before_its_complete_gate(self):
        commands = frontend_inventory.commands(self.config, 'cedar-embeddable-designer')
        dist = commands.index(['npm', 'run', 'dist'])
        self.assertLess(commands.index(['./browser/node_modules/.bin/playwright', 'install',
                                        '--with-deps', 'chromium', 'firefox', 'webkit']),
                        dist)
        self.assertLess(dist, commands.index(['npm', 'run', 'test:ci:prebuilt']))

    def test_all_three_framework_demos_have_lint_and_tests(self):
        for directory in ('cedar-cee-demo-angular-src','cedar-cee-demo-ember-src','cedar-cee-demo-react'):
            commands = frontend_inventory.commands(self.config,'cedar-component-demo',directory)
            self.assertIn(['npm','run','lint'],commands)
            self.assertTrue(any(c[-1] in ('test','test:ember') for c in commands))
