#!/usr/bin/env python3
"""Check out the captured hosted stack and attach fresh-start and smoke evidence before publication."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import docker_train
import npm_lock_availability

sys.path.insert(0, str(Path(__file__).parent.parent/'e2e/frontend-perf'))
import full_stack_ci


def checkout(home, state):
    version = full_stack_ci.guard(home, state)
    source, raw = docker_train.source_manifest(version, state)
    completion = json.loads((state/'docker/completed'/f'{version}.json').read_text())
    if hashlib.sha256(raw).hexdigest() != completion['sourceManifestSha256']:
        raise ValueError('Candidate and captured source manifest differ')
    if home.exists() and any(home.iterdir()):
        raise ValueError('Acceptance checkout must be empty')
    for repository in ('cedar-development','cedar-cli','cedar-docker-build','cedar-docker-deploy'):
        revision = source['repositories'][repository]
        if not docker_train.SHA_RE.fullmatch(revision):
            raise ValueError('Invalid captured source: '+repository)
        docker_train.checkout_one(repository, revision, home)


# The MCP servers sit outside the train, so the REST tier's mcp suite runs them at their own heads.
MCP_REPOSITORIES = ('cedar-artifact-rest-mcp', 'cedar-artifact-mcp', 'cedar-cee-mcp', 'bioportal-term-mcp')
MCP_BRANCH = 'main'


def smoke_sources(home, state, settings, maven_repository=None):
    """Give the smoke tiers the checkouts they read beside the stack they drive.

    The tiers read OpenAPI specifications and test resources from the train's repositories, so each
    is checked out at the commit the train captured. The term picker's response validation needs its
    dependencies installed, and the REST tier's mcp suite runs a jar built from its own repository.
    """
    stage_smoke_sources(home, state, full_stack_ci.guard(home, state), settings, maven_repository)


def stage_smoke_sources(home, state, version, settings, maven_repository=None):
    """The same, for a caller that has already established that it may write to this installation."""
    source, _ = docker_train.source_manifest(version, state)
    for repository, revision in sorted(source['repositories'].items()):
        if not docker_train.SHA_RE.fullmatch(revision):
            raise ValueError('Invalid captured source: '+repository)
        if not (home/repository).exists():
            docker_train.checkout_one(repository, revision, home)
    install_picker_dependencies(home/'cedar-embeddable-value-constraint-designer', state, version)
    for repository in MCP_REPOSITORIES:
        target = home/'mcp'/repository
        if not target.exists():
            docker_train.run(['git', 'clone', '--quiet', '--depth', '1', '--branch', MCP_BRANCH,
                              f'https://github.com/metadatacenter/{repository}.git', str(target)])
    build_mcp_jar(home/'mcp'/'cedar-artifact-rest-mcp', settings, maven_repository)


def install_picker_dependencies(picker, state, version):
    """Install the picker's locked dependencies, with the train's own build of any CEDAR package that is gone.

    Nexus deletes a development package seven days after its upload, and a lockfile can name one older
    than the train. The train keeps its own builds of those packages in a registry nothing is deleted
    from, and records them in its npm completion. Their pins are changed in a copy of the two npm
    files, so the checkout stays at the commit the train captured.
    """
    install = ['npm', 'ci', '--no-audit', '--no-fund']
    lock = json.loads((picker/'package-lock.json').read_text())
    gone = [entry for entry in npm_lock_availability.nexus_entries(lock)
            if not npm_lock_availability.published(entry['resolved'])]
    if not gone:
        docker_train.run(install, cwd=picker)
        return
    completion = json.loads((state/'npm/completed'/f'{version}.json').read_text())
    retained = {package['name']: package for package in completion.get('retainedPackages') or []}
    manifest = json.loads((picker/'package.json').read_text())
    for entry in gone:
        local = entry['path'].rsplit('node_modules/', 1)[-1]
        record = lock['packages'][entry['path']]
        name = record.get('name', local)
        kept = retained.get(name)
        if kept is None:
            raise ValueError(f"Nexus no longer serves {entry['resolved']}, and train {version} kept no build of {name}")
        print(f"Nexus no longer serves {name}@{entry['version']}; installing the train's own {kept['version']}.", flush=True)
        record.update(version=kept['version'], resolved=kept['tarball'], integrity=kept['integrity'])
        for declared in (manifest, lock['packages']['']):
            for group in ('dependencies', 'devDependencies'):
                if local in declared.get(group, {}):
                    declared[group][local] = kept['version'] if local == name else f"npm:{name}@{kept['version']}"
    with tempfile.TemporaryDirectory(prefix='.picker-dependencies-', dir=picker.parent) as folder:
        copy = Path(folder)
        (copy/'package.json').write_text(json.dumps(manifest, indent=2)+'\n')
        (copy/'package-lock.json').write_text(json.dumps(lock, indent=2)+'\n')
        shutil.copy(picker/'.npmrc', copy/'.npmrc')
        docker_train.run(install, cwd=copy)
        shutil.move(copy/'node_modules', picker/'node_modules')


def anonymous_git_environment():
    """An environment in which git reads with no credential, as the runner's clone does."""
    environment = {name: value for name, value in os.environ.items()
                   if not name.startswith(('GIT_CONFIG_KEY_', 'GIT_CONFIG_VALUE_'))
                   and name not in ('GIT_CONFIG_COUNT', 'GIT_ASKPASS', 'SSH_ASKPASS', 'GH_TOKEN', 'GITHUB_TOKEN')}
    environment.update(GIT_TERMINAL_PROMPT='0', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return environment


def probe_smoke_sources(runner=subprocess.run):
    """Resolve each MCP checkout smoke_sources clones, the way it clones it; return (repository, head).

    The clone is anonymous and asks for the MCP branch, so a private repository or one without that
    branch fails Docker verification an hour into a train. The train preflight asks here instead.
    """
    environment = anonymous_git_environment()
    heads, failures = [], []
    for repository in MCP_REPOSITORIES:
        url = f'https://github.com/metadatacenter/{repository}.git'
        try:
            result = runner(['git', '-c', 'credential.helper=', 'ls-remote', url, f'refs/heads/{MCP_BRANCH}'],
                            text=True, capture_output=True, check=False, env=environment, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as error:
            failures.append(f'{repository} cannot be resolved: {error}')
            continue
        if result.returncode:
            failures.append(f'{repository} is not readable without credentials')
            continue
        revision = (result.stdout or '').split()[:1]
        if not revision or not docker_train.SHA_RE.fullmatch(revision[0]):
            failures.append(f'{repository} has no {MCP_BRANCH} branch')
            continue
        heads.append((repository, revision[0]))
    if failures:
        raise ValueError('Docker verification clones every MCP server anonymously at '
                         f'{MCP_BRANCH}, and ' + '; '.join(failures))
    return heads


# The train's Maven settings ask Maven Central first, to spare Nexus's daily request budget, so a
# slow or failing Central download fails this build. A failed transfer from Central is retried a
# bounded number of times; a failure anywhere else, Nexus included, is reported at once, since
# another attempt against Nexus spends more of its budget.
MCP_BUILD_ATTEMPTS = 3
MCP_RETRY_SECONDS = 60
# An idle connection fails after this many milliseconds, rather than after Maven's default of
# thirty minutes, so a stalled download reaches the retry.
MAVEN_REQUEST_TIMEOUT_MS = 120000
CENTRAL_TRANSFER_FAILURE = re.compile(
    r'(?:Could not transfer|Could not resolve|Failed to read artifact descriptor)[^\n]*'
    r'(?:from/to central\b|repo\.maven\.apache\.org)')


NEXUS_BUDGET_ANSWER = re.compile(r'nexus\.bmir\.stanford\.edu[^\n]*\b(?:429|500)\b')


def central_transfer_failure(output):
    """Whether a failed Maven build reports a transfer from Maven Central as its cause.

    A build that Nexus also refused for its budget is not one, since another attempt asks Nexus again.
    """
    return bool(CENTRAL_TRANSFER_FAILURE.search(output)) and not NEXUS_BUDGET_ANSWER.search(output)


def build_mcp_jar(checkout, settings, maven_repository=None, sleep=time.sleep):
    """Build the REST MCP jar, retrying only a failed transfer from Maven Central.

    Maven runs in the MCP checkout, so a settings path relative to the workflow's directory
    would name a file that does not exist there. A local repository given here can be cached
    between runs, so most builds download nothing.
    """
    # The harness distribution can ship a Maven older than the MCP build plugins require.
    # Follow the same Maven version as the checked-out MCP's own CI.
    command = ['./mvnw', '-q', '-B', '-s', str(Path(settings).resolve()),
               f'-Daether.connector.requestTimeout={MAVEN_REQUEST_TIMEOUT_MS}']
    if maven_repository is not None:
        command.append(f'-Dmaven.repo.local={Path(maven_repository).resolve()}')
    command += ['package', '-DskipTests']
    for attempt in range(1, MCP_BUILD_ATTEMPTS+1):
        result = docker_train.run(command, cwd=checkout, capture=True, check=False)
        output = (result.stdout or '')+(result.stderr or '')
        sys.stdout.write(output)
        if not result.returncode:
            return
        if attempt == MCP_BUILD_ATTEMPTS or not central_transfer_failure(output):
            raise RuntimeError(f'command {docker_train.describe_return_code(result.returncode)}: '+' '.join(command))
        print(f'Maven Central failed a transfer; building again in {MCP_RETRY_SECONDS*attempt} s '
              f'(attempt {attempt+1} of {MCP_BUILD_ATTEMPTS}).', flush=True)
        sleep(MCP_RETRY_SECONDS*attempt)


def smoke_judge(home):
    """The gate `cedarcli test e2e` records for, from the captured CLI, so both judge one way."""
    sys.path.insert(0, str(home/'cedar-cli'))
    from org.metadatacenter import smoke_gate

    def judge(report, state, version):
        return smoke_gate.train_findings(report, smoke_gate.train_subject(home, state, version))
    return judge


def record(home, state, report_path, smoke_path, judge=None):
    version = full_stack_ci.guard(home, state)
    raw = report_path.read_bytes(); report = json.loads(raw)
    metadata = report['metadata']; deployment = metadata['deployment']
    required = {'workspace-dashboard','monitoring-dashboard','bridging-dashboard','content-index','term-picker'}
    required |= {family+'-'+size for family in ('cee-standalone','ced-standalone','ced-integrated',
                  'designer','workspace-editor','openview') for size in ('small','large')}
    samples = report['samples']
    expected = {(scenario, cache) for scenario in required for cache in ('cold','warm')}
    observed = {(sample['scenario'], sample['cache']) for sample in samples}
    if (not report.get('complete') or len(samples) != 34 or observed != expected
            or any(sample['status'] != 'ok' or sample['profile'] != 'normal' or sample['repeat'] != 1 for sample in samples)
            or metadata.get('adjustments') != [] or deployment.get('mode') != 'direct'
            or deployment.get('train') != version
            or deployment.get('bootstrap', {}).get('compatibilityMounts') is not False
            or deployment.get('bootstrap', {}).get('emptyVolumes') is not True):
        raise ValueError('Fresh-stack acceptance needs all 17 real pages/components without compatibility adjustments')
    path = state/'docker/completed'/f'{version}.json'
    completion = json.loads(path.read_text())
    if completion['images'] != deployment['images']:
        raise ValueError('Acceptance did not exercise this verified image inventory')
    smoke_raw = smoke_path.read_bytes(); smoke = json.loads(smoke_raw)
    findings = (judge or smoke_judge(home))(smoke, state, version)
    if findings:
        raise ValueError('Whole-stack smoke did not pass on the verified Docker stack: '+'; '.join(findings))
    run = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    completion['freshStackAcceptance'] = {
        'status':'passed', 'completedAt':report['finishedAt'], 'reportSha256':hashlib.sha256(raw).hexdigest(),
        'run':run,
        'scenarios':sorted(required), 'successfulSamples':len(samples), 'timingsReportingOnly':True,
        'emptyVolumes':True, 'compatibilityMounts':False, 'applicationPages':'deployment-nginx',
        'tooling':deployment['tooling'], 'resourceLimits':deployment['resourceLimits'],
    }
    completion['wholeStackSmoke'] = {
        'status':'passed', 'blocking':True, 'findings':[], 'completedAt':smoke['finishedAt'], 'reportSha256':hashlib.sha256(smoke_raw).hexdigest(),
        'run':run, 'sourcesDigest':smoke['sourcesDigest'], 'durationSeconds':smoke['durationSeconds'],
        'tiers':{tier:result['verdict'] for tier, result in smoke['tiers'].items()},
    }
    docker_train.write_json(path, completion)
    print('Fresh-stack acceptance passed: 17 modern scenarios, 34 cold/warm checks; no executable overlays.')
    print('Whole-stack smoke passed: '+', '.join(sorted(smoke['tiers']))+f" tiers against train {version}.")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['checkout','smoke-sources','record','probe-smoke-sources'])
    parser.add_argument('--state',type=Path,help='The build-trains state checkout; every action but probe-smoke-sources needs it')
    parser.add_argument('--report',type=Path)
    parser.add_argument('--smoke-report',type=Path,help='The record cedarcli test e2e --train wrote')
    parser.add_argument('--settings',type=Path,default=Path(__file__).parent/'maven-train-settings.xml')
    parser.add_argument('--maven-repository',type=Path,help='Local Maven repository for the MCP build, kept between runs')
    args=parser.parse_args()
    if args.action=='probe-smoke-sources':
        try:heads=probe_smoke_sources()
        except ValueError as error:sys.exit(f'ERROR: {error}')
        for repository,revision in heads:print(f'OK {repository} {MCP_BRANCH} {revision}')
        return
    if args.state is None:parser.error(f'{args.action} needs --state')
    home=Path(os.environ['CEDAR_HOME'])
    if args.action=='checkout':checkout(home,args.state)
    elif args.action=='smoke-sources':smoke_sources(home,args.state,args.settings,args.maven_repository)
    elif args.report is None or args.smoke_report is None:
        parser.error('record needs --report and --smoke-report')
    else:record(home,args.state,args.report,args.smoke_report)


if __name__=='__main__':main()
