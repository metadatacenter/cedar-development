"""One-off diagnostic proof; never writes train state or qualifying smoke-gate evidence."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

home = Path(os.environ['CEDAR_HOME'])
sys.path.insert(0, str(home/'cedar-cli'))
from org.metadatacenter import smoke_gate
from org.metadatacenter.util.InvocationContext import InvocationContext, use_context, invocation_environment
from org.metadatacenter.util.ModeManager import ModeManager
sys.path.insert(0, str(home/'cedar-development/ops/e2e/frontend-perf'))
import full_stack_ci

state = Path(os.environ['GITHUB_WORKSPACE'])/'build-trains'
train = full_stack_ci.guard(home, state)
e2e = home/'cedar-development/ops/e2e'
output = Path(os.environ['RUNNER_TEMP'])/'docker-smoke-proof'
output.mkdir()
repository = home/'cedar-development'
source = json.loads((state/'trains'/f'{train}.json').read_text())
captured = source['repositories']['cedar-development']
actual = subprocess.check_output(['git','rev-parse','HEAD'], cwd=repository, text=True).strip()
changed = subprocess.check_output(['git','diff','--name-only',captured,'HEAD','--','ops/e2e'],
                                  cwd=repository, text=True).splitlines()
if changed != ['ops/e2e/rest/suites/term-search.mjs']:
    raise ValueError('Only the reviewed term-search correction may differ from the captured harness')
delta = subprocess.check_output(['git','diff',captured,'HEAD','--','ops/e2e'], cwd=repository)
(output/'harness.patch').write_bytes(delta)
started = dt.datetime.now(dt.timezone.utc)
report = {'kind':'diagnostic-docker-smoke', 'qualifiesTrainOrRelease':False,
          'train':train, 'capturedHarness':captured, 'testedHarness':actual,
          'harnessDiffSha256':hashlib.sha256(delta).hexdigest(),
          'emptyVolumes':True, 'compatibilityMounts':False,
          'startedAt':started.isoformat(), 'tiers':{}}

with use_context(InvocationContext()):
    ModeManager.bootstrap(['test','e2e','--train',train,'--train-state',str(state)])
    environment = dict(invocation_environment())
    subject = smoke_gate.train_subject(home,state,train)
    report['verifiedImages'] = subject.record()
    problems = smoke_gate.container_findings(subject)
    if problems:
        raise ValueError('; '.join(problems))
    if subject.cee_version:
        environment['CEDAR_EXPECT_CEE_VERSION'] = subject.cee_version
    rest_report = output/'rest.json'
    split_report = output/'split.json'
    search_report = output/'search.json'
    browser_reports = output/'browser'
    commands = {
        'rest':['npm','run','smoke:rest','--',f'--report={rest_report}'],
        'browser':['npm','run','smoke'],
        'split':['npm','run','smoke:workspace:modern:full','--',f'--report={split_report}'],
        'search':['npm','run','smoke:search','--',f'--report={search_report}'],
    }
    # Run the same four commands and evidence validators as the captured CLI, serially so the
    # REST clean-stack inventory finishes before any browser fixture is created. Keep the image
    # subject and corrected harness identity separate; this is not a new source-qualified train.
    for tier in smoke_gate.TIERS:
        env = dict(environment)
        if tier == 'browser':
            env['CEDAR_BROWSER_SMOKE_REPORTS'] = str(browser_reports)
        log = output/f'{tier}.log'
        tier_started = dt.datetime.now(dt.timezone.utc)
        budget = smoke_gate.REST_BUDGET_SECONDS if tier == 'rest' else 7200
        print(f'Running {tier}: {commands[tier]}', flush=True)
        try:
            with log.open('w') as stream:
                result = subprocess.run(commands[tier], cwd=e2e, env=env, stdout=stream,
                                        stderr=subprocess.STDOUT, timeout=budget, check=False)
            code = result.returncode
        except subprocess.TimeoutExpired:
            code = 124
        tier_finished = dt.datetime.now(dt.timezone.utc)
        details = {'exitCode':code,'command':commands[tier], 'budgetSeconds':budget,
                   'startedAt':tier_started.isoformat(), 'finishedAt':tier_finished.isoformat(),
                   'durationSeconds':(tier_finished-tier_started).total_seconds()}
        if tier == 'rest':
            details.update(smoke_gate._rest_details(rest_report,e2e/'rest/expected-checks.json',allow_dirty_mcp=False))
        elif tier == 'browser':
            details.update(smoke_gate._browser_details(browser_reports,e2e/'browser-steps.json'))
        elif tier == 'split':
            details.update(smoke_gate._split_details(split_report,code))
            details.update(smoke_gate._split_evidence(split_report,e2e/'journey-scenarios.json',code))
        elif tier == 'search':
            details.update(smoke_gate._search_details(search_report))
        details['verdict'] = 'PASS' if code == 0 and details.get('evidenceValid') is True else 'FAIL'
        report['tiers'][tier] = details
        (output/'verification.json').write_text(json.dumps(report,indent=2)+'\n')
        print(f"{tier}: {details['verdict']}", flush=True)
        print('\n'.join(log.read_text().splitlines()[-100:]), flush=True)
    report['imageChangesDuringRun'] = smoke_gate.container_findings(subject)

report['finishedAt'] = dt.datetime.now(dt.timezone.utc).isoformat()
passed = all(t['verdict']=='PASS' for t in report['tiers'].values()) and not report['imageChangesDuringRun']
report['verdict'] = 'PASS' if passed else 'FAIL'
(output/'verification.json').write_text(json.dumps(report,indent=2)+'\n')
print(f"Diagnostic fresh-stack smoke: {report['verdict']}; image train {train}; corrected harness {actual}")
raise SystemExit(0 if passed else 1)
