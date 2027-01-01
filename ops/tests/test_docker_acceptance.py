import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'build'))

import copy
import io
import subprocess
from contextlib import redirect_stderr, redirect_stdout
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import docker_acceptance as acceptance


# The failure that stopped train 3.0.7-dev.20261213.0819, as Maven printed it.
CENTRAL_FAILURE = ('[ERROR] Plugin org.jacoco:jacoco-maven-plugin:0.8.16 or one of its dependencies could not be '
                   'resolved: Failed to read artifact descriptor for org.jacoco:jacoco-maven-plugin:jar:0.8.16: '
                   'Could not transfer artifact org.jacoco:jacoco-maven-plugin:pom:0.8.16 from/to central '
                   '(https://repo.maven.apache.org/maven2): transfer failed\n')


class AcceptanceTest(unittest.TestCase):
    def test_completion_requires_every_direct_scenario_without_compatibility_patches(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);state=root/'build-trains';train='2.9.34-dev.20261108.1806'
            target=state/'docker/completed'/f'{train}.json';target.parent.mkdir(parents=True)
            completion={'version':train,'images':[{}]*27}
            names={'workspace-dashboard','monitoring-dashboard','bridging-dashboard','content-index','term-picker'}
            names|={family+'-'+size for family in ('cee-standalone','ced-standalone','ced-integrated','designer','workspace-editor','openview') for size in ('small','large')}
            report={'complete':True,'finishedAt':'now','metadata':{'adjustments':[], 'deployment':{
                'mode':'direct','train':train,'bootstrap':{'emptyVolumes':True,'compatibilityMounts':False},
                'images':completion['images'],'tooling':{},'resourceLimits':{}}},'samples':[
                {'scenario':name,'cache':cache,'status':'ok','profile':'normal','repeat':1} for name in names for cache in ('cold','warm')]}
            env={'GITHUB_ACTIONS':'true','RUNNER_ENVIRONMENT':'github-hosted','GITHUB_WORKSPACE':directory,
                 'CEDAR_TRAIN_VERSION':train,'GITHUB_REPOSITORY':'metadatacenter/cedar-development','GITHUB_RUN_ID':'123'}
            with patch.dict(os.environ,env,clear=True):
                smoke={'finishedAt':'later','sourcesDigest':'d'*16,'durationSeconds':1.0,
                       'tiers':{tier:{'verdict':'PASS'} for tier in ('rest','browser','split','search')}}
                smoke_path=root/'smoke.json';smoke_path.write_text(json.dumps(smoke))
                judged=[]
                smoke_defects={f'smoke-{tier}':f'the {tier} smoke was FAIL'
                               for tier in ('rest','browser','split','search')}
                smoke_defects.update({'smoke-incomplete':'the search smoke is missing',
                                      'smoke-identity':'the smoke run tested different verified images'})
                def judge(report,judged_state,version):
                    judged.append((report,judged_state,version))
                    return [smoke_defects[defect]] if defect in smoke_defects else []
                for defect in ('missing','failed','duplicate','lab','overlay','patched','different-images',*smoke_defects,None):
                    with self.subTest(defect=defect):
                        candidate=copy.deepcopy(report)
                        if defect=='missing':candidate['samples'].pop()
                        if defect=='failed':candidate['samples'][0]['status']='failed'
                        if defect=='duplicate':candidate['samples'][0]=candidate['samples'][1]
                        if defect=='lab':candidate['metadata']['deployment']['mode']='lab'
                        if defect=='overlay':candidate['metadata']['deployment']['bootstrap']['compatibilityMounts']=True
                        if defect=='patched':candidate['metadata']['adjustments']=[{'change':'domain'}]
                        if defect=='different-images':candidate['metadata']['deployment']['images']=[]
                        target.write_text(json.dumps(completion));before=target.read_bytes()
                        report_path=root/'report.json';report_path.write_text(json.dumps(candidate))
                        if defect:
                            with self.assertRaises(ValueError) as raised:
                                acceptance.record(root/'CEDAR',state,report_path,smoke_path,judge)
                            if defect in smoke_defects:
                                self.assertIn(smoke_defects[defect],str(raised.exception))
                            self.assertEqual(target.read_bytes(),before)
                        else:
                            acceptance.record(root/'CEDAR',state,report_path,smoke_path,judge)
                            written=json.loads(target.read_text())
                            proof=written['freshStackAcceptance']
                            self.assertEqual(proof['successfulSamples'],34)
                            self.assertEqual(proof['status'],'passed')
                            smoke_proof=written['wholeStackSmoke']
                            self.assertEqual(smoke_proof['status'],'passed')
                            self.assertIs(smoke_proof['blocking'],True)
                            self.assertEqual(smoke_proof['findings'],[])
                            self.assertEqual(smoke_proof['tiers'],{tier:'PASS' for tier in ('rest','browser','split','search')})
                            self.assertEqual(judged[-1][1:],(state,train))

    def test_smoke_sources_gives_maven_settings_it_can_open_from_the_mcp_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)/'CEDAR'
            (home/'cedar-embeddable-value-constraint-designer').mkdir(parents=True)
            (home/'cedar-embeddable-value-constraint-designer'/'package-lock.json').write_text('{}')
            for repository in acceptance.MCP_REPOSITORIES:
                (home/'mcp'/repository).mkdir(parents=True)
            commands = []
            with patch.object(acceptance.full_stack_ci, 'guard', return_value='2.9.38-dev.20261124.1851'), \
                 patch.object(acceptance.docker_train, 'source_manifest', return_value=({'repositories': {}}, None)), \
                 patch.object(acceptance.docker_train, 'run', side_effect=lambda command, **options: commands.append((command, options)) or subprocess.CompletedProcess(command, 0, '', '')):
                acceptance.smoke_sources(home, Path(directory)/'state', Path('controller/ops/build/maven-train-settings.xml'))
            [(maven, options)] = [entry for entry in commands if '-s' in entry[0]]
            self.assertEqual(maven[0], './mvnw')
            settings = Path(maven[maven.index('-s')+1])
            self.assertTrue(settings.is_absolute())
            self.assertEqual(settings, Path('controller/ops/build/maven-train-settings.xml').resolve())
            self.assertEqual(options['cwd'], home/'mcp'/'cedar-artifact-rest-mcp')

    def install_picker(self, served, retained):
        """Install a picker that pins two CEDAR packages; return its checkout's files and each npm run."""
        base = 'https://nexus.bmir.stanford.edu/repository/'
        tokens, model = '@org.metadatacenter/cedar-design-tokens', '@org.metadatacenter/cedar-model-typescript-library'
        manifest = {'dependencies': {'cedar-model-typescript-library': f'npm:{model}@1-old', 'tslib': '^2.8.1'},
                    'devDependencies': {tokens: '1-old'}}
        lock = {'packages': {
            '': json.loads(json.dumps(manifest)),
            f'node_modules/{tokens}': {'version': '1-old', 'resolved': base+'tokens-old.tgz', 'integrity': 'old'},
            'node_modules/cedar-model-typescript-library': {
                'name': model, 'version': '1-old', 'resolved': base+'model-old.tgz', 'integrity': 'old'},
            'node_modules/tslib': {'version': '2.8.1', 'resolved': 'https://registry.npmjs.org/tslib.tgz'}}}
        kept = [{'name': name, 'version': '1-train', 'tarball': f'{base}{word}-train.tgz', 'integrity': 'train'}
                for name, word in ((tokens, 'tokens'), (model, 'model')) if name in retained]
        runs = []

        def run(command, cwd):
            files = {name: json.loads((cwd/name).read_text()) for name in ('package.json', 'package-lock.json')}
            runs.append((cwd, files))
            (cwd/'node_modules'/'typescript').mkdir(parents=True)

        with tempfile.TemporaryDirectory() as directory:
            picker, state = Path(directory)/'picker', Path(directory)/'state'
            picker.mkdir()
            (state/'npm/completed').mkdir(parents=True)
            (state/'npm/completed/v1.json').write_text(json.dumps({'retainedPackages': kept}))
            for name, content in (('package.json', manifest), ('package-lock.json', lock)):
                (picker/name).write_text(json.dumps(content))
            (picker/'.npmrc').write_text('')
            with patch.object(acceptance.npm_lock_availability, 'published', side_effect=lambda url: url in served), \
                 patch.object(acceptance.docker_train, 'run', side_effect=run), redirect_stdout(io.StringIO()):
                acceptance.install_picker_dependencies(picker, state, 'v1')
            self.assertEqual(manifest, json.loads((picker/'package.json').read_text()))
            self.assertEqual(lock, json.loads((picker/'package-lock.json').read_text()))
            self.assertTrue((picker/'node_modules/typescript').is_dir())
            self.assertEqual({'picker', 'state'}, {path.name for path in Path(directory).iterdir()})
            [(cwd, files)] = runs
            return cwd == picker, files

    def test_picker_pins_that_nexus_still_serves_are_installed_as_locked(self):
        base = 'https://nexus.bmir.stanford.edu/repository/'
        in_place, files = self.install_picker({base+'tokens-old.tgz', base+'model-old.tgz'}, ())
        self.assertTrue(in_place)
        self.assertEqual('1-old', files['package.json']['devDependencies']['@org.metadatacenter/cedar-design-tokens'])

    def test_picker_pins_that_nexus_deleted_are_installed_from_the_train(self):
        tokens, model = '@org.metadatacenter/cedar-design-tokens', '@org.metadatacenter/cedar-model-typescript-library'
        in_place, files = self.install_picker(set(), (tokens, model))
        self.assertFalse(in_place)
        packages = files['package-lock.json']['packages']
        for declared in (files['package.json'], packages['']):
            self.assertEqual({'cedar-model-typescript-library': f'npm:{model}@1-train', 'tslib': '^2.8.1'},
                             declared['dependencies'])
            self.assertEqual({tokens: '1-train'}, declared['devDependencies'])
        for path, word in ((f'node_modules/{tokens}', 'tokens'), ('node_modules/cedar-model-typescript-library', 'model')):
            self.assertEqual(('1-train', f'https://nexus.bmir.stanford.edu/repository/{word}-train.tgz', 'train'),
                             tuple(packages[path][key] for key in ('version', 'resolved', 'integrity')))
        self.assertEqual('2.8.1', packages['node_modules/tslib']['version'])

    def test_a_deleted_picker_pin_the_train_kept_no_build_of_is_named(self):
        with self.assertRaisesRegex(ValueError, 'tokens-old.tgz, and train v1 kept no build of'):
            self.install_picker(set(), ())

    def test_mcp_build_uses_the_cached_repository_and_fails_a_stalled_download(self):
        commands = []
        def run(command, **options):
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, '', '')
        with patch.object(acceptance.docker_train, 'run', side_effect=run):
            acceptance.build_mcp_jar(Path('mcp'), Path('settings.xml'), Path('cache'), sleep=lambda seconds: None)
        [command] = commands
        self.assertIn('-Dmaven.repo.local='+str(Path('cache').resolve()), command)
        self.assertIn(f'-Daether.connector.requestTimeout={acceptance.MAVEN_REQUEST_TIMEOUT_MS}', command)

    def mcp_build(self, outputs):
        results = iter(outputs); commands = []; pauses = []
        def run(command, **options):
            commands.append(command)
            returncode, output = next(results)
            return subprocess.CompletedProcess(command, returncode, output, '')
        with patch.object(acceptance.docker_train, 'run', side_effect=run), redirect_stdout(io.StringIO()):
            try:
                acceptance.build_mcp_jar(Path('mcp'), Path('settings.xml'), sleep=pauses.append)
                error = None
            except RuntimeError as failure:
                error = failure
        return len(commands), pauses, error

    def test_mcp_build_survives_a_transient_central_transfer_failure(self):
        attempts, pauses, error = self.mcp_build([(1, CENTRAL_FAILURE), (0, '')])
        self.assertEqual((attempts, error), (2, None))
        self.assertEqual(pauses, [acceptance.MCP_RETRY_SECONDS])

    def test_mcp_build_survives_central_limiting_its_rate(self):
        # The scheduled smoke of 2026-12-12 met this answer from Central.
        limited = CENTRAL_FAILURE.replace('transfer failed\n', 'transfer failed for https://repo.maven.apache.org/'
                                          'maven2/org/jacoco/jacoco-maven-plugin/0.8.16/jacoco-maven-plugin-0.8.16.pom, '
                                          'status: 429 -> [Help 1]\n')
        self.assertIn('status: 429', limited)
        attempts, pauses, error = self.mcp_build([(1, limited), (1, limited), (0, '')])
        self.assertEqual((attempts, error), (3, None))
        self.assertEqual(pauses, [acceptance.MCP_RETRY_SECONDS, 2*acceptance.MCP_RETRY_SECONDS])

    def test_mcp_build_gives_up_after_its_bounded_attempts(self):
        attempts, pauses, error = self.mcp_build([(1, CENTRAL_FAILURE)]*acceptance.MCP_BUILD_ATTEMPTS)
        self.assertEqual(attempts, acceptance.MCP_BUILD_ATTEMPTS)
        self.assertEqual(len(pauses), acceptance.MCP_BUILD_ATTEMPTS-1)
        self.assertIsNotNone(error)

    def test_mcp_build_reports_a_code_or_nexus_failure_at_once(self):
        compile_error = '[ERROR] COMPILATION ERROR : Foo.java:[3,1] cannot find symbol\n'
        nexus_budget = ('[ERROR] Failed to execute goal on project x: Could not transfer artifact a:b:jar:1 '
                        'from/to cedar-maven-dev (https://nexus.bmir.stanford.edu/repository/cedar-maven-dev/): '
                        'status code: 429\n')
        both = CENTRAL_FAILURE+nexus_budget
        for output in (compile_error, nexus_budget, both):
            with self.subTest(output=output[:40]):
                attempts, pauses, error = self.mcp_build([(1, output)])
                self.assertEqual((attempts, pauses), (1, []))
                self.assertIsNotNone(error)

    def test_workflows_cache_the_mcp_build_and_hand_it_the_repository(self):
        root = Path(__file__).resolve().parents[2]/'.github/workflows'
        for name in ('build-train.yml', 'whole-stack-smoke.yml'):
            with self.subTest(workflow=name):
                workflow = (root/name).read_text()
                cache = workflow.index('path: ${{ runner.temp }}/mcp-maven-repository')
                build = workflow.index('smoke-sources --state')
                self.assertLess(cache, build)
                self.assertIn('--maven-repository "$RUNNER_TEMP/mcp-maven-repository"', workflow[build:].splitlines()[0])
                # Saved straight after the build, so a later failing step cannot discard the downloads.
                save = workflow.index('uses: actions/cache/save@v6', build)
                next_step = workflow.index('      - name:', build)
                self.assertLess(save, workflow.index('      - name:', next_step+1))

    def test_train_cannot_publish_before_acceptance(self):
        workflow=(Path(__file__).resolve().parents[2]/'.github/workflows/build-train.yml').read_text()
        final=workflow.split('  verify-docker-train:',1)[1]
        steps=re.split(r'^      - ',final,flags=re.M)[1:]
        names=[step.splitlines()[0].removeprefix('name: ') for step in steps]
        ordered=['Pull and verify all 27 core images','Initialize an empty installation without compatibility mounts',
                 'Start the verified candidate from empty volumes',
                 'Check real deployed pages and standalone components with real APIs and SSO',
                 'Run every whole-stack smoke tier against the candidate',
                 'Record required fresh-stack acceptance','Advance the completed Docker-train pointer']
        positions=[names.index(name) for name in ordered]
        self.assertEqual(positions,sorted(positions))
        for position in positions:
            self.assertNotRegex(steps[position],r'(?m)^        (?:if|continue-on-error):')


class ProbeSmokeSourcesTest(unittest.TestCase):
    """The train preflight's question about the MCP checkouts smoke_sources clones."""

    def probe(self, answers):
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs['env']))
            repository = command[-2].rsplit('/', 1)[1].removesuffix('.git')
            code, output = answers.get(repository, (0, f'{"a" * 40}\trefs/heads/main\n'))
            return subprocess.CompletedProcess(command, code, output, '')
        return calls, runner

    def test_every_mcp_repository_is_resolved_at_its_branch_without_credentials(self):
        calls, runner = self.probe({})
        with patch.dict(os.environ, {'GH_TOKEN': 'secret', 'GIT_CONFIG_COUNT': '1',
                                     'GIT_CONFIG_KEY_0': 'credential.helper', 'GIT_CONFIG_VALUE_0': 'store'}):
            heads = acceptance.probe_smoke_sources(runner)
        self.assertEqual([(repository, 'a' * 40) for repository in acceptance.MCP_REPOSITORIES], heads)
        for command, environment in calls:
            self.assertEqual(command[-1], f'refs/heads/{acceptance.MCP_BRANCH}')
            self.assertIn('credential.helper=', command)
            for name in ('GH_TOKEN', 'GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0', 'GIT_CONFIG_VALUE_0'):
                self.assertNotIn(name, environment)
            self.assertEqual(os.devnull, environment['GIT_CONFIG_GLOBAL'])

    def test_every_unreadable_or_branchless_repository_is_named(self):
        _, runner = self.probe({'cedar-cee-mcp': (128, ''), 'bioportal-term-mcp': (0, '')})
        with self.assertRaises(ValueError) as refused:
            acceptance.probe_smoke_sources(runner)
        message = str(refused.exception)
        self.assertIn('cedar-cee-mcp is not readable without credentials', message)
        self.assertIn('bioportal-term-mcp has no main branch', message)

    def test_the_probe_command_prints_one_head_per_repository(self):
        heads = [(repository, 'b' * 40) for repository in acceptance.MCP_REPOSITORIES]
        output = io.StringIO()
        with patch.object(sys, 'argv', ['docker_acceptance.py', 'probe-smoke-sources']), \
                patch.object(acceptance, 'probe_smoke_sources', return_value=heads), redirect_stdout(output):
            acceptance.main()
        self.assertEqual([f'OK {repository} main {"b" * 40}' for repository in acceptance.MCP_REPOSITORIES],
                         output.getvalue().splitlines())

    def test_the_other_actions_still_need_the_state_checkout(self):
        with patch.object(sys, 'argv', ['docker_acceptance.py', 'checkout']), \
                redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            acceptance.main()
