#!/usr/bin/env python3
"""Transfer one train candidate between isolated gates; publish only complete evidence."""
from __future__ import annotations

import argparse
import copy
import io
import json
from pathlib import Path
import subprocess
import tarfile

import frontend_inventory
import frontend_train as train

CEE = 'cedar-embeddable-editor'
CED = 'cedar-embeddable-designer'
WORKSPACE = 'cedar-workspace'
HOST = 'cedar-template-designer'
SHARDS = 4
EXCLUDED = {'.git', 'node_modules', '.angular', 'coverage', 'test-results',
            'test-results-container', 'playwright-report', 'blob-report', '__pycache__'}


def context(args):
    plan = train.load_json(args.state / 'npm/trains' / f'{args.version}.json')
    source, content = train.source_manifest(args.state, args.version)
    if plan['sourceManifestSha256'] != train.sha256_bytes(content):
        raise RuntimeError('Candidate plan and source disagree')
    return plan, source, train.load_json(args.config)


def identity(args, plan):
    # Frontend preparation is appended later; the immutable dependency graph is the input.
    inputs = {k: v for k, v in plan.items() if k != 'frontendPreparation'}
    return {'version': args.version, 'planSha256': train.sha256_bytes(train.canonical_bytes(inputs)),
            'configSha256': train.path_sha256(args.config)}


def archive_candidate(args, plan, repository, data):
    args.artifact.mkdir(parents=True, exist_ok=True)
    root = args.workspace / repository
    archive = args.artifact / 'candidate.tar.gz'
    def include(member):
        if any(part in EXCLUDED for part in Path(member.name).parts):
            return None
        if member.issym() or member.islnk():
            # Outputs must be portable; never transfer links into another checkout.
            raise RuntimeError(f'Candidate contains a link: {member.name}')
        return member
    with tarfile.open(archive, 'w:gz') as output:
        output.add(root, arcname=repository, filter=include)
    receipt = {**identity(args, plan), 'repository': repository,
               'archiveSha256': train.path_sha256(archive), 'data': data}
    train.write_json(args.artifact / 'candidate.json', receipt)
    return receipt


def restore(args, plan, repository):
    receipt = train.load_json(args.artifact / 'candidate.json')
    if any(receipt.get(k) != v for k, v in identity(args, plan).items()) or receipt.get('repository') != repository:
        raise RuntimeError('Candidate belongs to different train inputs')
    archive = args.artifact / 'candidate.tar.gz'
    if train.path_sha256(archive) != receipt['archiveSha256']:
        raise RuntimeError('Candidate archive checksum mismatch')
    source, _ = train.source_manifest(args.state, args.version)
    train.repository_root(args.workspace, source, repository)
    with tarfile.open(archive) as stream:
        for member in stream.getmembers():
            parts = Path(member.name).parts
            if not parts or parts[0] != repository or '..' in parts or any(p in EXCLUDED for p in parts) or not (member.isfile() or member.isdir()):
                raise RuntimeError('Unsafe candidate archive member')
        stream.extractall(args.workspace, filter='data')
    return receipt


def test_inventory(report):
    found = []
    def walk(suites):
        for suite in suites:
            for spec in suite.get('specs', []):
                for test in spec['tests']:
                    found.append((spec['id'] + ':' + test['projectName'], test))
            walk(suite.get('suites', []))
    if report.get('errors'):
        raise RuntimeError('Playwright reported errors')
    walk(report['suites'])
    if not found or len({key for key, _ in found}) != len(found):
        raise RuntimeError('Empty or duplicate Playwright inventory')
    return dict(found)


def inventory(root, environment, directory, extra=()):
    result = subprocess.run(['node', 'node_modules/playwright/cli.js', 'test', '--list',
                             '--reporter=json', *extra], cwd=root / directory,
                            env=environment, check=True, capture_output=True, text=True)
    return sorted(test_inventory(json.loads(result.stdout)))


def environment(args, plan, repository, *, include_integration=True):
    config = train.load_json(args.config)
    env = train.verification_environment(
        config, plan, repository, args.workspace,
        include_integration=include_integration,
    )
    env.update(CI='1', CEDAR_TEST_WORKERS=str(args.workers),
               VITEST_MAX_WORKERS=str(args.workers), NG_BUILD_MAX_WORKERS=str(args.workers))
    return env


def _integration_list_env(config, repository, env):
    """Mark declared integration inputs truthy for Playwright --list before sibling tarballs publish."""
    row = next(
        (r for r in frontend_inventory.surfaces(config)
         if (r['repository'], r['directory']) == (repository, '.')),
        {},
    )
    listed = dict(env)
    for item in row.get('integrationInputs', []):
        listed.setdefault(item['variable'], '/dev/null')
    return listed


def prepare_ced(args):
    plan, source, config = context(args)
    component = next(c for c in plan['components'] if c['repository'] == CED)
    root, revision = train.repository_root(args.workspace, source, CED)
    if revision != component['revision']:
        raise RuntimeError('CED source and plan disagree')
    train.assert_clean_repository(root, CED)
    train.stamp_package_version(root, component['version'])
    train.wire_components(args, plan, CED)
    train.wire_model(args, plan, CED, config)
    skip_browser = bool(getattr(args, 'skip_browser_tests', False))
    # CED preparation runs before sibling bundles publish; real CEF_BUNDLE/PICKER_BUNDLE
    # tarballs are fetched and verified inside check_ced when browser shards run.
    env = environment(args, plan, CED, include_integration=False)
    if skip_browser:
        assembly = train.assembly_commands(config, CED)
        for command in assembly:
            train.run_command(command, root, env)
        if component['distCommand'] not in assembly:
            train.run_command(component['distCommand'], root, env)
        browser, visual = [], []
    else:
        commands = frontend_inventory.commands(config, CED)
        if commands.count(['npm', 'run', 'test:ci:prebuilt']) != 1:
            raise RuntimeError('CED gate recipe changed; update distributed coverage')
        for command in commands:
            if train.is_playwright_install(command):
                continue
            train.run_command(['node', 'scripts/test-gate.mjs', 'prepare:prebuilt']
                              if command == ['npm', 'run', 'test:ci:prebuilt'] else command, root, env)
        list_env = _integration_list_env(config, CED, env)
        browser = inventory(root, list_env, 'browser')
        visual = inventory(root, {**list_env, 'CED_VISUAL': '1'}, 'browser', ['visual.spec.ts'])
    package = root / component['stagedPackage']
    built = train.load_json(package / 'package.json')
    if (built['name'], built['version']) != (component['name'], component['version']):
        raise RuntimeError('CED candidate has wrong identity')
    data = {
        'packageSha256': train.path_sha256(package),
        'packagePath': component['stagedPackage'],
        'browser': browser,
        'visual': visual,
    }
    if skip_browser:
        data['browserSkippedCertifiedLocally'] = True
    archive_candidate(args, plan, CED, data)


def check_ced(args):
    plan, _, _ = context(args)
    receipt = restore(args, plan, CED)
    root = args.workspace / CED
    env = environment(args, plan, CED)
    train.run_command(['npm', 'ci'], root, env)
    train.run_command(['npm', '--prefix', 'browser', 'ci'], root, env)
    report = root / 'browser' / 'train-report.json'
    report.unlink(missing_ok=True)
    if args.lane == 'visual':
        # The original ARM64 container and baseline selection are unchanged.
        command = ['bash', 'browser/run-in-container.sh', 'visual']
        report_config(root / 'browser', 'train-report.json')
        command += ['--config=train-report.config.ts']
        expected = receipt['data']['visual']
    else:
        shard = int(args.lane)
        if not 1 <= shard <= SHARDS:
            raise ValueError('Invalid CED shard')
        train.run_command(['./browser/node_modules/.bin/playwright', 'install', '--with-deps',
                           'chromium', 'firefox', 'webkit'], root, env)
        expected = inventory(root, env, 'browser', [f'--shard={shard}/{SHARDS}'])
        report_config(root / 'browser', 'train-report.json')
        command = ['npm', 'run', 'test:browser:prebuilt', '--', f'--shard={shard}/{SHARDS}',
                   '--config=train-report.config.ts']
    train.run_command(command, root, env)
    completed = test_inventory(train.load_json(report))
    if sorted(completed) != expected or any(t.get('status') not in {'expected', 'skipped', 'flaky'} for t in completed.values()):
        raise RuntimeError('Shard did not complete its entire test inventory')
    if train.path_sha256(root / receipt['data']['packagePath']) != receipt['data']['packageSha256']:
        raise RuntimeError('Tests changed the candidate package')
    train.write_json(args.results / f'ced-{args.lane}.json', {
        **identity(args, plan), 'archiveSha256': receipt['archiveSha256'],
        'lane': args.lane, 'tests': expected})


def report_config(directory, output):
    # Playwright loads TypeScript config through its own loader, including in the container. The
    # wrapper is TypeScript too, so the package's own module type decides how the config and the
    # modules it imports load. A CommonJS wrapper required them as CommonJS, and a spec in an ES
    # module package that imported one of those modules then found none of its named exports.
    (directory / 'train-report.config.ts').write_text(
        "import base from './playwright.config';\n"
        "export default {...base, reporter: [['line'], ['json', {outputFile: "
        + json.dumps(output) + "}]]};\n")


def require_results(args, plan, receipt, prefix='ced', lanes=None):
    lanes = lanes or [str(i) for i in range(1, SHARDS + 1)] + ['visual']
    covered = {'browser': [], 'visual': []}
    for lane in lanes:
        result = train.load_json(args.results / f'{prefix}-{lane}.json')
        if any(result.get(k) != v for k, v in identity(args, plan).items()) or result.get('archiveSha256') != receipt['archiveSha256'] or result.get('lane') != lane:
            raise RuntimeError('Shard evidence belongs to different candidate inputs')
        covered['visual' if lane == 'visual' else 'browser'] += result['tests']
    for group, tests in covered.items():
        if sorted(tests) != receipt['data'][group]:
            raise RuntimeError(f'Missing or duplicate {group} test coverage')


def verify_published_candidate(plan, expected, package):
    verified = train.verify_record(plan['registry'], expected)
    content = train.fetch(verified['tarball'])
    if train.sha256_bytes(content) != verified['tarballSha256']:
        raise RuntimeError('Published tarball changed after verification')
    with tarfile.open(fileobj=io.BytesIO(content), mode='r:gz') as archive:
        actual = {m.name.removeprefix('package/'): archive.extractfile(m).read()
                  for m in archive.getmembers() if m.isfile()}
    local = {p.relative_to(package).as_posix(): p.read_bytes()
             for p in package.rglob('*') if p.is_file()}
    # npm always omits package-lock.json (npm-shrinkwrap.json is shipped instead).
    local.pop('package-lock.json', None)
    # npm normalizes package.json; its published identity is checked by verify_record.
    # Compare its semantic fields as well as every other shipped byte.
    actual_manifest = json.loads(actual.pop('package.json'))
    local_manifest = json.loads(local.pop('package.json'))
    if actual != local or any(actual_manifest.get(k) != v for k, v in local_manifest.items()):
        raise RuntimeError('Published package differs from the tested candidate')
    return verified


def _browser_certified_locally(args, receipt, flag_name='skip_browser_tests') -> bool:
    explicit = getattr(args, flag_name, None)
    enabled = bool(getattr(args, 'skip_browser_tests', False)) if explicit is None else bool(explicit)
    return bool(
        enabled
        and receipt.get('data', {}).get('browserSkippedCertifiedLocally') is True
    )


def publish_ced(args):
    plan, _, _ = context(args)
    receipt = restore(args, plan, CED)
    if not _browser_certified_locally(args, receipt):
        require_results(args, plan, receipt)
    component = next(c for c in plan['components'] if c['repository'] == CED)
    package = args.workspace / CED / receipt['data']['packagePath']
    if train.path_sha256(package) != receipt['data']['packageSha256']:
        raise RuntimeError('CED package checksum mismatch')
    if not train.existing_verified_package(plan['registry'], component):
        train.run_command(['npm', 'publish', str(package), '--tag', 'dev', '--registry', plan['registry']], args.workspace / CED)
    verified = verify_published_candidate(plan, component, package)
    train.record_library_completion(args.state, 'ced', plan, component, verified)


def prepare_cee(args):
    plan, source, config = context(args)
    expected = plan['cee']
    train.verify_record(plan['registry'], plan['model'])
    root, revision = train.repository_root(args.workspace, source, CEE)
    if revision != expected['revision']:
        raise RuntimeError('CEE source and plan disagree')
    train.assert_clean_repository(root, CEE)
    train.stamp_package_version(root, expected['version'])
    train.wire_components(args, plan, CEE)
    dependency = config['cee']['modelDependency']
    for consumer in expected['modelConsumers']:
        train.install_exact_alias((root / consumer['manifest']).parent, dependency,
            plan['model']['name'], plan['model']['version'])
        train.require_exact_alias(root / consumer['manifest'], root / consumer['lock'],
            dependency, plan['model']['name'], plan['model']['version'])
    skip_browser = bool(getattr(args, 'skip_browser_tests', False))
    env = environment(args, plan, CEE)
    if skip_browser:
        for command in train.assembly_commands(config, CEE):
            if command == ['npm', '--prefix', 'harness', 'ci']:
                continue
            train.run_command(command, root, env)
        train.run_command(['npm', 'run', 'audit:prod'], root, env)
        public_sha = ''
        browser = []
    else:
        commands = frontend_inventory.commands(config, CEE)
        if commands.count(['npm', 'run', 'test:ci:prebuilt']) != 1:
            raise RuntimeError('CEE gate recipe changed; update distributed coverage')
        for command in commands:
            train.run_command(['npm', 'run', 'test:ci:nonvisual:prebuilt']
                if command == ['npm', 'run', 'test:ci:prebuilt'] else command, root, env)
        train.run_command(['npm', 'run', 'audit:prod'], root, env)
        train.run_command(['npm', '--prefix', 'visual', 'run', 'fixtures'], root, env)
        public_sha = train.path_sha256(root / 'visual/public')
        browser = inventory(root, env, 'visual')
    package_path = 'dist-npm/cedar-embeddable-editor'
    package = root / package_path
    built = train.load_json(package / 'package.json')
    if (built['name'], built['version']) != (expected['name'], expected['version']):
        raise RuntimeError('CEE candidate has wrong identity')
    data = {
        'packageSha256': train.path_sha256(package),
        'packagePath': package_path,
        'publicSha256': public_sha,
        'browser': browser,
        'visual': [],
    }
    if skip_browser:
        data['browserSkippedCertifiedLocally'] = True
    archive_candidate(args, plan, CEE, data)


def check_cee(args):
    plan, _, _ = context(args)
    receipt = restore(args, plan, CEE)
    root = args.workspace / CEE
    env = environment(args, plan, CEE)
    shard = int(args.lane)
    if not 1 <= shard <= SHARDS:
        raise ValueError('Invalid CEE shard')
    train.run_command(['npm', 'ci'], root, env)
    train.run_command(['npm', '--prefix', 'visual', 'ci'], root, env)
    expected = inventory(root, env, 'visual', [f'--shard={shard}/{SHARDS}'])
    report_config(root / 'visual', 'train-report.json')
    report = root / 'visual/train-report.json'
    report.unlink(missing_ok=True)
    train.run_command(['bash', 'visual/run-in-container.sh', '--prebuilt',
        f'--shard={shard}/{SHARDS}', '--config=train-report.config.ts'], root, env)
    completed = test_inventory(train.load_json(report))
    if sorted(completed) != expected or any(t.get('status') not in {'expected', 'skipped', 'flaky'} for t in completed.values()):
        raise RuntimeError('CEE shard did not complete its entire test inventory')
    if (train.path_sha256(root / receipt['data']['packagePath']) != receipt['data']['packageSha256']
            or train.path_sha256(root / 'visual/public') != receipt['data']['publicSha256']):
        raise RuntimeError('Tests changed the CEE candidate')
    train.write_json(args.results / f'cee-{args.lane}.json', {
        **identity(args, plan), 'archiveSha256': receipt['archiveSha256'],
        'lane': args.lane, 'tests': expected})


def publish_cee(args):
    plan, _, _ = context(args)
    receipt = restore(args, plan, CEE)
    if not _browser_certified_locally(args, receipt):
        require_results(args, plan, receipt, prefix='cee', lanes=[str(i) for i in range(1, SHARDS + 1)])
    expected = plan['cee']
    package = args.workspace / CEE / receipt['data']['packagePath']
    if train.path_sha256(package) != receipt['data']['packageSha256']:
        raise RuntimeError('CEE package checksum mismatch')
    if not train.existing_verified_package(plan['registry'], expected):
        train.run_command(['npm', 'publish', str(package), '--tag', 'dev', '--registry', plan['registry']], args.workspace / CEE)
    verified = verify_published_candidate(plan, expected, package)
    train.record_library_completion(args.state, 'cee', plan, expected, verified)


def workspace_browser_command(config):
    """The single visual Playwright command Workspace's gate declares."""
    row = next(s for s in config['surfaces'] if s['repository'] == WORKSPACE)
    visual = ['npm', 'run', 'test:visual']
    matches = [cmd for cmd in row['verify'] if cmd == visual]
    if len(matches) != 1:
        raise RuntimeError('Workspace gate recipe changed; update distributed coverage')
    return visual


def workspace_preparation_config(config):
    prepared = copy.deepcopy(config)
    row = next(s for s in prepared['surfaces'] if s['repository'] == WORKSPACE)
    visual = workspace_browser_command(prepared)
    row['verify'].remove(visual)
    return prepared


def _workspace_checksum(root: Path) -> str:
    return f"{train.path_sha256(root / '.workspace-build')}|{train.path_sha256(root / 'app')}"


def prepare_workspace(args):
    plan, source, config = context(args)
    root, _ = train.repository_root(args.workspace, source, WORKSPACE)
    train.assert_clean_repository(root, WORKSPACE)
    skip_browser = bool(getattr(args, 'skip_browser_tests', False))
    result = train.prepare_repository(args, plan, workspace_preparation_config(config), WORKSPACE)
    if skip_browser:
        browser = []
    else:
        env = environment(args, plan, WORKSPACE)
        train.run_command(['npm', '--prefix', 'browser', 'ci'], root, env)
        browser = inventory(root, env, 'browser')
    data = {
        'result': result,
        'workspaceSha256': _workspace_checksum(root),
        'browser': browser,
        'visual': [],
    }
    if skip_browser:
        data['browserSkippedCertifiedLocally'] = True
    archive_candidate(args, plan, WORKSPACE, data)


def check_workspace(args):
    plan, _, config = context(args)
    receipt = restore(args, plan, WORKSPACE)
    root = args.workspace / WORKSPACE
    shard = int(args.lane)
    if not 1 <= shard <= SHARDS:
        raise ValueError('Invalid Workspace shard')
    env = environment(args, plan, WORKSPACE)
    train.run_command(['npm', 'ci'], root, env)
    train.run_command(['npm', '--prefix', 'browser', 'ci'], root, env)
    expected = inventory(root, env, 'browser', [f'--shard={shard}/{SHARDS}'])
    host_report_config(root / 'browser')
    report = root / 'browser/train-report.json'
    report.unlink(missing_ok=True)
    visual = workspace_browser_command(config)
    train.run_command([*visual, '--', f'--shard={shard}/{SHARDS}', '--config=train-report.config.mjs'], root, env)
    completed = test_inventory(train.load_json(report))
    if sorted(completed) != expected or any(t.get('status') not in {'expected', 'skipped', 'flaky'} for t in completed.values()):
        raise RuntimeError('Workspace shard did not complete its entire test inventory')
    if _workspace_checksum(root) != receipt['data']['workspaceSha256']:
        raise RuntimeError('Tests changed the Workspace candidate')
    train.write_json(args.results / f'workspace-{args.lane}.json', {
        **identity(args, plan), 'archiveSha256': receipt['archiveSha256'],
        'lane': args.lane, 'tests': expected})


def restore_workspace(args, plan):
    local = argparse.Namespace(**vars(args))
    local.artifact = args.verified_workspace
    local.results = getattr(args, 'workspace_results', None)
    receipt = restore(local, plan, WORKSPACE)
    if not _browser_certified_locally(args, receipt, 'skip_workspace_browser_tests'):
        require_results(local, plan, receipt, 'workspace', [str(i) for i in range(1, SHARDS + 1)])
    expected_sha = receipt['data'].get('workspaceSha256')
    if expected_sha and _workspace_checksum(args.workspace / WORKSPACE) != expected_sha:
        raise RuntimeError('Restored Workspace differs from tested candidate')
    return receipt['data']['result']


def independent_consumers(config):
    """Every release surface except the separately gated Workspace and CED host."""
    repositories = {s['repository'] for s in frontend_inventory.surfaces(config) if s.get('release')}
    repositories -= {WORKSPACE, HOST}
    # A new CED consumer must not silently run before its producer passes.
    dependent = {c['repository'] for p in config['components'] if p['repository'] == CED
                 for c in p['consumers']}
    if repositories & dependent:
        raise RuntimeError('Independent consumer now depends on CED; update train scheduling')
    return sorted(repositories)


def prepare_consumer(args):
    plan, source, config = context(args)
    if args.repository not in independent_consumers(config):
        raise ValueError('Not an independent release consumer')
    root, _ = train.repository_root(args.workspace, source, args.repository)
    train.assert_clean_repository(root, args.repository)
    result = train.prepare_repository(args, plan, config, args.repository)
    archive_candidate(args, plan, args.repository, {'result': result})


def restore_consumers(args, plan, config):
    repositories = independent_consumers(config)
    directory = args.verified_consumers
    expected = {f'consumer-{repository}' for repository in repositories}
    if {p.name for p in directory.iterdir() if p.is_dir()} != expected:
        raise RuntimeError('Missing or unexpected verified consumer artifacts')
    results = {}
    for repository in repositories:
        local = argparse.Namespace(**vars(args))
        local.artifact = directory / f'consumer-{repository}'
        results[repository] = restore(local, plan, repository)['data']['result']
    return results


def host_browser_command(config):
    """The host's browser command, and the variables it sets with an ``env`` prefix.

    The shards run this command in the preparation's place, so they must run it with the same
    variables: ``CEDAR_REQUIRE_SHARED_EDITORS=1`` keeps the shared-editors spec in the suite.
    """
    row = next(s for s in config['surfaces'] if s['repository'] == HOST)
    browser = ['npm', 'run', 'test:browser']
    matches = []
    for command in row['verify']:
        if command[-len(browser):] != browser:
            continue
        prefix = command[:-len(browser)]
        if prefix and (prefix[0] != 'env' or not all('=' in p and not p.startswith('-') for p in prefix[1:])):
            raise RuntimeError('Designer host gate recipe changed; update distributed coverage')
        matches.append((command, dict(p.split('=', 1) for p in prefix[1:])))
    if len(matches) != 1:
        raise RuntimeError('Designer host gate recipe changed; update distributed coverage')
    return matches[0]


def host_preparation_config(config):
    prepared = copy.deepcopy(config)
    row = next(s for s in prepared['surfaces'] if s['repository'] == HOST)
    command, _ = host_browser_command(prepared)
    row['verify'].remove(command)
    # Browser binaries are installed inside each check-host shard; prepare-host only lists tests.
    install = host_browser_install(prepared)
    row['setup'].remove(install)
    return prepared


def prepare_host(args):
    plan, source, config = context(args)
    root, _ = train.repository_root(args.workspace, source, HOST)
    train.assert_clean_repository(root, HOST)
    skip_browser = bool(getattr(args, 'skip_browser_tests', False))
    result = train.prepare_repository(args, plan, host_preparation_config(config), HOST)
    if skip_browser:
        browser = []
    else:
        env = {**environment(args, plan, HOST), **host_browser_command(config)[1]}
        browser = inventory(root, env, 'browser')
    data = {
        'result': result,
        'appSha256': train.path_sha256(root / 'app'),
        'browser': browser,
        'visual': [],
    }
    if skip_browser:
        data['browserSkippedCertifiedLocally'] = True
    archive_candidate(args, plan, HOST, data)


def host_report_config(directory):
    (directory / 'train-report.config.mjs').write_text(
        "import base from './playwright.config.mjs';\n"
        "export default {...base, reporter: [['line'], ['json', {outputFile: 'train-report.json'}]]};\n")


def host_browser_install(config):
    """The Playwright install that the host's own setup declares.

    A shard launches every engine the host's browser suite names. It therefore installs what the
    reactor and the release install for the host, and keeps no list of its own.
    """
    row = next(s for s in config['surfaces'] if s['repository'] == HOST)
    installs = [command for command in row.get('setup', [])
                if command[0].endswith('playwright') and 'install' in command]
    if len(installs) != 1:
        raise RuntimeError('Designer host setup must declare exactly one Playwright browser install')
    return installs[0]


def check_host(args):
    plan, _, config = context(args)
    receipt = restore(args, plan, HOST)
    root = args.workspace / HOST
    shard = int(args.lane)
    if not 1 <= shard <= SHARDS:
        raise ValueError('Invalid Designer host shard')
    env = {**environment(args, plan, HOST), **host_browser_command(config)[1]}
    train.run_command(['npm', 'ci'], root, env)
    train.run_command(['npm', '--prefix', 'browser', 'ci'], root, env)
    train.run_command(host_browser_install(config), root, env)
    expected = inventory(root, env, 'browser', [f'--shard={shard}/{SHARDS}'])
    host_report_config(root / 'browser')
    report = root / 'browser/train-report.json'
    report.unlink(missing_ok=True)
    # Bypass only the host's preparation hook: the transferred app is the tested candidate.
    train.run_command(['npm', '--prefix', 'browser', 'test', '--',
                       f'--shard={shard}/{SHARDS}', '--config=train-report.config.mjs'], root, env)
    completed = test_inventory(train.load_json(report))
    if sorted(completed) != expected or any(t.get('status') not in {'expected', 'skipped', 'flaky'} for t in completed.values()):
        raise RuntimeError('Designer host shard did not complete its entire test inventory')
    if train.path_sha256(root / 'app') != receipt['data']['appSha256']:
        raise RuntimeError('Tests changed the Designer host candidate')
    train.write_json(args.results / f'host-{args.lane}.json', {
        **identity(args, plan), 'archiveSha256': receipt['archiveSha256'],
        'lane': args.lane, 'tests': expected})


def restore_host(args, plan):
    local = argparse.Namespace(**vars(args))
    local.artifact = args.verified_host
    local.results = args.host_results
    receipt = restore(local, plan, HOST)
    if not _browser_certified_locally(args, receipt, 'skip_host_browser_tests'):
        require_results(local, plan, receipt, 'host', [str(i) for i in range(1, SHARDS + 1)])
    if train.path_sha256(args.workspace / HOST / 'app') != receipt['data']['appSha256']:
        raise RuntimeError('Restored Designer host differs from tested candidate')
    return receipt['data']['result']


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=['prepare-ced', 'check-ced', 'publish-ced', 'prepare-workspace',
                                       'check-workspace', 'prepare-cee', 'check-cee', 'publish-cee',
                                       'prepare-consumer', 'prepare-host', 'check-host'])
    p.add_argument('--version', required=True)
    p.add_argument('--workspace', type=Path, required=True)
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--artifact', type=Path, required=True)
    p.add_argument('--results', type=Path)
    p.add_argument('--lane')
    p.add_argument('--repository')
    p.add_argument('--workers', type=int, default=4, choices=range(1, 17))
    p.add_argument('--config', type=Path, default=train.DEFAULT_CONFIG)
    p.add_argument('--skip-browser-tests', action='store_true')
    return p


if __name__ == '__main__':
    args = parser().parse_args()
    globals()[args.command.replace('-', '_')](args)
