import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'build'))

import copy
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import docker_acceptance as acceptance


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
                def judge(report,judged_state,version):
                    judged.append((report,judged_state,version))
                    return ['the browser smoke was FAIL'] if defect=='smoke' else []
                for defect in ('missing','failed','duplicate','lab','overlay','patched','different-images','smoke',None):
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
                        if defect=='smoke':
                            # The Docker smoke is advisory: a failed tier is recorded, not raised.
                            acceptance.record(root/'CEDAR',state,report_path,smoke_path,judge)
                            smoke_proof=json.loads(target.read_text())['wholeStackSmoke']
                            self.assertEqual(smoke_proof['status'],'advisory-failed')
                            self.assertEqual(smoke_proof['findings'],['the browser smoke was FAIL'])
                            self.assertIs(smoke_proof['blocking'],False)
                        elif defect:
                            with self.assertRaises(ValueError):acceptance.record(root/'CEDAR',state,report_path,smoke_path,judge)
                            self.assertEqual(target.read_bytes(),before)
                        else:
                            acceptance.record(root/'CEDAR',state,report_path,smoke_path,judge)
                            written=json.loads(target.read_text())
                            proof=written['freshStackAcceptance']
                            self.assertEqual(proof['successfulSamples'],34)
                            self.assertEqual(proof['status'],'passed')
                            smoke_proof=written['wholeStackSmoke']
                            self.assertEqual(smoke_proof['status'],'passed')
                            self.assertEqual(smoke_proof['tiers'],{tier:'PASS' for tier in ('rest','browser','split','search')})
                            self.assertEqual(judged[-1][1:],(state,train))

    def test_smoke_sources_gives_maven_settings_it_can_open_from_the_mcp_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)/'CEDAR'
            (home/'cedar-embeddable-term-picker').mkdir(parents=True)
            for repository in acceptance.MCP_REPOSITORIES:
                (home/'mcp'/repository).mkdir(parents=True)
            commands = []
            with patch.object(acceptance.full_stack_ci, 'guard', return_value='2.9.38-dev.20261124.1851'), \
                 patch.object(acceptance.docker_train, 'source_manifest', return_value=({'repositories': {}}, None)), \
                 patch.object(acceptance.docker_train, 'run', side_effect=lambda command, **options: commands.append((command, options))):
                acceptance.smoke_sources(home, Path(directory)/'state', Path('controller/ops/build/maven-train-settings.xml'))
            [(maven, options)] = [entry for entry in commands if entry[0][0] == 'mvn']
            settings = Path(maven[maven.index('-s')+1])
            self.assertTrue(settings.is_absolute())
            self.assertEqual(settings, Path('controller/ops/build/maven-train-settings.xml').resolve())
            self.assertEqual(options['cwd'], home/'mcp'/'cedar-artifact-rest-mcp')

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
        advisory=names.index('Run every whole-stack smoke tier against the candidate')
        for position in positions:
            if position==advisory:
                self.assertRegex(steps[position],r'(?m)^        continue-on-error: true$')
                self.assertNotRegex(steps[position],r'(?m)^        if:')
                continue
            self.assertNotRegex(steps[position],r'(?m)^        (?:if|continue-on-error):')
