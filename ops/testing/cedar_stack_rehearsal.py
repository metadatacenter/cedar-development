#!/usr/bin/env python3
"""Rehearse upgrades, outages, sign-in and search on a disposable Docker stack.

  upgrade   boot release N-1, seed it, move the same volumes to N, run N's migrations, compare
  faults    interrupt one dependency at a time during live writes and check every store agrees
  identity  tokens from another issuer, an external identity provider, and the sign-in pages
  search    search a stack that holds nothing but the corpus, so queries need no marker and totals are exact

Every action writes to volumes it later abandons, so each refuses any host that has not been marked
disposable. A GitHub-hosted runner marks itself in the workflow. On a workstation,
disposable_docker_host.py creates a separate Docker host and runs this script inside it.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

CONTROLLER = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(CONTROLLER/'ops/build'), str(CONTROLLER/'ops/e2e/frontend-perf')]
import acceptance_harness  # noqa: E402
import docker_train  # noqa: E402
import full_stack_ci  # noqa: E402

MARKER = Path('/etc/cedar-disposable-host')
MIGRATIONS = Path(__file__).with_name('upgrade-migrations.json')
TOOLING = ('cedar-development', 'cedar-cli', 'cedar-docker-build', 'cedar-docker-deploy')
HOSTS = ('auth resource user group messaging monitor bridge terminology open openview workspace designer monitoring '
         'bridging content cedar shared artifact worker repo').split()
IMAGE_PREFIX = 'nexus.bmir.stanford.edu/docker-cedar'
LOCAL_IMAGE_PREFIX = 'metadatacenter'
FRONTEND = 'cedar-frontend-'
REBUILD_FAILURE = 'Error in search index regeneration executor'
CONTAINER = re.compile(r'^(infra|server|frontend)-[a-z0-9-]+$')
# The benchmark this installation comes from caps memory for runs of a few minutes. A rehearsal writes for an
# hour, and the kernel then killed Neo4j at the benchmark's cap, which reads as a failure of the release.
MEMORY_LIMITS = {'neo4j': '3g', 'opensearch': '2g', 'server': '1g'}


def require_disposable(marker=MARKER, platform=sys.platform):
    if platform != 'linux' or not marker.is_file():
        raise ValueError(f'This rehearsal replaces and discards CEDAR data. It runs only on a Linux host marked by {marker}; '
                         'on a workstation use ops/testing/disposable_docker_host.py')


def raise_memory_limits(home):
    for part in ('cedar-infrastructure', 'cedar-microservices'):
        path = home/'cedar-docker-deploy'/part/'docker-compose.override.yml'
        override = json.loads(path.read_text())
        for name, settings in override['services'].items():
            limit = MEMORY_LIMITS.get(name.split('-')[0])
            if limit:
                settings['mem_limit'] = limit
        path.write_text(json.dumps(override))


def release_of(train):
    """The release a train was built for, as a comparable tuple."""
    return tuple(int(part) for part in docker_train.validate_train(train).split('-')[0].split('.'))


def previous_release(target, completed):
    """The newest completed train of the release before the target's."""
    older = [train for train in completed if release_of(train) < release_of(target)]
    if not older:
        raise ValueError(f'No completed train precedes {target}')
    newest = max(release_of(train) for train in older)
    return max((train for train in older if release_of(train) == newest), key=docker_train.train_key)


def stack_images(completion):
    """The images a stack runs. A train also records base images, which only a build needs."""
    return [image['reference'] for image in completion['images'] if CONTAINER.match(image['image'].removeprefix('cedar-'))]


def pull_published(references):
    """Pull published images this host lacks, preferring native manifests and falling back to amd64."""
    def pull(reference):
        if acceptance_harness.docker_exists(reference):
            return
        result = subprocess.run(['docker', 'pull', '--quiet', reference], capture_output=True, text=True)
        if result.returncode == 0:
            return
        output = f'{result.stderr}\n{result.stdout}'.lower()
        if 'no matching manifest for' in output:
            subprocess.run(['docker', 'pull', '--quiet', '--platform', 'linux/amd64', reference], check=True)
            return
        raise subprocess.CalledProcessError(result.returncode, result.args, output=result.stdout, stderr=result.stderr)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(pull, references))


def image_version(home):
    """The tag a local build gives its images."""
    return re.search(r'^export IMAGE_VERSION=(\S+)$', (home/'cedar-docker-build/bin/cedar-images-base.sh').read_text(), re.M)[1]


def migrations_between(source, target, plan):
    """Steps for every version after the source, up to and including the target, in version order."""
    low, high = release_of(source), release_of(target)
    versions = {tuple(int(part) for part in version.split('.')): steps for version, steps in plan['versions'].items()}
    return [step for version in sorted(versions) if low < version <= high for step in versions[version]]


def exported(text):
    return dict(re.findall(r'^export ([A-Z][A-Z0-9_]*)=(.*)$', text, re.M))


def missing_settings(installed, template):
    """Settings the target release's template declares and the existing installation does not."""
    present = exported(installed)
    return {name: value for name, value in exported(template).items() if name not in present}


def migration_failure(result):
    """The admin tool can report an error and still exit with 0, so its output is read as well."""
    if result['returncode']:
        return f"exit status {result['returncode']}"
    line = next((line for line in result['output'].splitlines() if re.search(r'\bERROR\b', line)), None)
    return line and line.strip()[:300]


class Rehearsal:
    def __init__(self, root, state, output, local=None):
        self.root, self.state, self.output, self.local = root, state, output, local
        self.home = root/'CEDAR'
        self.output.mkdir(parents=True, exist_ok=True)
        self.report = {'schemaVersion': 1, 'startedAt': now(), 'steps': [], 'findings': []}
        os.environ.update(CEDAR_HOME=str(self.home), CEDAR_IMAGE_PREFIX=LOCAL_IMAGE_PREFIX if local else IMAGE_PREFIX,
                          CEDAR_BASE_IMAGE_PREFIX=LOCAL_IMAGE_PREFIX if local else IMAGE_PREFIX+'-internal',
                          CEDAR_KEYCLOAK_BASE='http://127.0.0.1:8080',
                          NODE_TLS_REJECT_UNAUTHORIZED='0', RUNNER_TEMP=str(root/'tmp'))
        (root/'tmp').mkdir(exist_ok=True)

    # ── running things ──────────────────────────────────────────────────────

    def step(self, name, action):
        print(f'\n== {name}', flush=True)
        started = time.monotonic()
        entry = {'name': name, 'status': 'failed'}
        self.report['steps'].append(entry)
        try:
            value = action()
            # A script that ran to its end and reported failures returns its exit status.
            entry['status'] = 'failed' if value else 'passed'
            return value
        finally:
            entry['seconds'] = round(time.monotonic()-started, 1)
            print(f"== {name}: {entry['status']} in {entry['seconds']} s", flush=True)
            self.save()

    def save(self):
        (self.output/'rehearsal.json').write_text(json.dumps(self.report, indent=1)+'\n')

    def find(self, what):
        self.report['findings'].append(what)
        print(f'  ✗ {what}', flush=True)

    def harness(self, *command, check=True, mounts=()):
        mounted = [part for path in (self.root, CONTROLLER, *mounts) for part in ('--mount', str(path))]
        result = subprocess.run([sys.executable, str(CONTROLLER/'ops/build/acceptance_harness.py'), 'run', '--cedar-home',
                                 str(self.home), *mounted, '--workdir', str(self.root), '--', *command], stdin=subprocess.DEVNULL)
        if check and result.returncode:
            raise RuntimeError(f'{command[0]} … exited with {result.returncode}')
        return result.returncode

    def cedarcli(self, *arguments, check=True):
        return self.harness('bash', str(self.home/'cedar-cli/cli.sh'), *arguments, check=check)

    def node(self, script, *arguments, check=True):
        """Run a rehearsal script from this checkout with the installation's own settings."""
        profile = self.home/'cedar-development/bin/templates/cedar-profile-docker.sh'
        return self.harness('bash', '-c', 'set +u; source "$0" >/dev/null 2>&1 || true; exec node "$@"', str(profile),
                            str(CONTROLLER/'ops/e2e/rehearsal'/script), *map(str, arguments), check=check)

    # ── the installation ────────────────────────────────────────────────────

    def revisions(self, train):
        manifest, _ = docker_train.source_manifest(train, self.state)
        return {repository: manifest['repositories'][repository] for repository in TOOLING}

    def harness_dockerfile(self):
        """Prefer the Dockerfile paired with the installation's ops/e2e lockfile so Playwright versions match."""
        installed = self.home/'cedar-development/ops/build/acceptance-harness.Dockerfile'
        if installed.is_file() and (installed.parent/acceptance_harness.SCHEMATHESIS_LOCK).is_file():
            return installed
        return CONTROLLER/'ops/build/acceptance-harness.Dockerfile'

    def prepare_harness(self):
        dockerfile = self.harness_dockerfile()
        if self.local:
            # The published harness is for Intel processors. A local rehearsal builds its own under another
            # name, so that the others, whose captures are compared, keep using the published one.
            inputs = acceptance_harness.input_paths(self.home, dockerfile)
            image = f'cedar-acceptance-harness-local:{acceptance_harness.compute_tag(*inputs)}'
            if not acceptance_harness.docker_exists(image):
                acceptance_harness.build_image(image, *inputs)
            acceptance_harness.link_harness_envs(self.home)
        else:
            output = self.root/'tmp/harness.env'
            output.unlink(missing_ok=True)
            subprocess.run([sys.executable, str(CONTROLLER/'ops/build/acceptance_harness.py'), 'ensure', '--cedar-home',
                            str(self.home), '--dockerfile', str(dockerfile), '--link', '--output-env', str(output)], check=True)
            image = output.read_text().strip().split('=', 1)[1]
        os.environ['CEDAR_ACCEPTANCE_HARNESS_IMAGE'] = image
        # The rehearsal scripts run from this checkout, so they resolve the harness's packages too.
        modules = CONTROLLER/'ops/e2e/node_modules'
        if not modules.exists() and not modules.is_symlink():
            modules.symlink_to('/opt/cedar-harness/e2e/node_modules')

    def install(self, train):
        if self.home.exists():
            raise ValueError(f'{self.home} already exists; a rehearsal starts from an empty installation')
        leftovers = subprocess.check_output(['docker', 'volume', 'ls', '-q'], text=True).split()
        if leftovers:
            raise ValueError(f'A rehearsal starts without volumes; this host holds {len(leftovers)}')
        if self.local:
            shutil.copytree(self.local, self.home, symlinks=True)
            self.report['sources'] = {repository: self.checkout_state(self.home/repository) for repository in TOOLING}
            self.report['jars'] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                                   for path in sorted(self.home.glob('cedar-*/**/target/*.jar'))}
        else:
            self.home.mkdir(parents=True)
            for repository, revision in self.revisions(train).items():
                docker_train.checkout_one(repository, revision, self.home)
        full_stack_ci.prepare_installation(self.home, train)
        raise_memory_limits(self.home)
        # A runner's workflow has already added the names, with the privilege that needs.
        if 'resource.metadatacenter.orgx' not in Path('/etc/hosts').read_text():
            with open('/etc/hosts', 'a', encoding='utf-8') as hosts:
                hosts.write('127.0.0.1 '+' '.join(f'{name}.metadatacenter.orgx' for name in HOSTS)+'\n')
        self.prepare_harness()
        self.cedarcli('mode', 'docker')
        self.cedarcli('env', 'artifact-key', 'init')
        self.cedarcli('docker', 'setup', 'one-time-setup')
        # An empty terminology store answers nothing, so the stack gets the smoke's small fixture.
        subprocess.run([sys.executable, str(self.home/'cedar-development/ops/terminology/terminology_fixture.py'), 'install',
                        '--store', str(self.home/'cedar-term')], check=True)

    @staticmethod
    def checkout_state(checkout):
        git = lambda *arguments: subprocess.check_output(['git', *arguments], cwd=checkout, text=True).strip()
        return {'commit': git('rev-parse', 'HEAD'), 'modified': bool(git('status', '--porcelain'))}

    def build_images(self, train):
        """Build the infrastructure and the servers from the local checkouts, and take the frontends from the train.

        An image built from a checkout installs the frontend packages of an earlier release.
        """
        # The harness's Docker client has no BuildKit plugin, which the server images need, so it borrows this host's.
        plugins = json.loads(subprocess.check_output(['docker', 'info', '--format', '{{json .ClientInfo.Plugins}}'], text=True))
        buildx = next(plugin['Path'] for plugin in plugins if plugin['Name'] == 'buildx')
        for group in ('infra', 'microservices'):
            self.harness('env', f'BUILDX_CONFIG={self.root}/tmp/buildx', 'bash', str(self.home/'cedar-cli/cli.sh'),
                         'docker', 'build', group, '--local', mounts=[buildx])
        version = image_version(self.home)
        published = [reference for reference in self.published(train) if FRONTEND in reference]
        pull_published(published)
        services = {}
        for reference in published:
            name = reference.rsplit('/', 1)[1].split(':')[0]
            subprocess.run(['docker', 'tag', reference, f'{LOCAL_IMAGE_PREFIX}/{name}:{version}'], check=True)
            platform = subprocess.check_output(
                ['docker', 'image', 'inspect', '--format', '{{.Os}}/{{.Architecture}}', reference], text=True,
            ).strip()
            services[name.removeprefix('cedar-')] = {'platform': platform or 'linux/amd64'}
        (self.home/'cedar-docker-deploy/cedar-frontend/docker-compose.override.yml').write_text(json.dumps({'services': services}))

    def published(self, train):
        return stack_images(json.loads((self.state/f'docker/completed/{train}.json').read_text()))

    def require_images(self, train):
        """Nexus keeps a development image for seven days, so an older train may have none left to pull."""
        images = self.published(train)
        def available(reference):
            return any(subprocess.run(['docker', *command, reference], capture_output=True).returncode == 0
                       for command in (['image', 'inspect'], ['manifest', 'inspect']))
        with ThreadPoolExecutor(max_workers=8) as pool:
            missing = [reference for reference, found in zip(images, pool.map(available, images)) if not found]
        if missing:
            raise ValueError(f'{len(missing)} of {len(images)} images of {train} are neither here nor in Nexus, which removes them '
                             'after seven days. Choose another train.')

    def start(self, train, timeout=900):
        if not self.local:
            pull_published(self.published(train))
        images = ['--local' if self.local else f'--train={train}', '--pull', 'never']
        self.cedarcli('docker', 'start', 'all', *images, '--timeout', str(timeout))

    def switch_tooling(self, train):
        """Move the four tooling checkouts to the target release, as an operator's pull does.

        Settings files belong to the installation and stay. A setting the new release introduces is
        added with its template value and reported, since every operator has to add it too.
        """
        for repository, revision in self.revisions(train).items():
            target = self.home/repository
            docker_train.run(['git', 'fetch', '--quiet', '--depth', '1', 'origin', revision], cwd=target)
            docker_train.run(['git', 'checkout', '--quiet', '--detach', 'FETCH_HEAD'], cwd=target)
        added = {}
        for name in ('set-env-internal.sh', 'set-env-external.sh'):
            installed = self.home/name
            template = (self.home/'cedar-development/bin/templates'/name).read_text()
            for setting, value in missing_settings(installed.read_text(), template).items():
                added[setting] = name
                with installed.open('a') as stream:
                    stream.write(f'\nexport {setting}={value}\n')
        self.report['newSettings'] = added
        for setting, name in added.items():
            print(f'  · {name} gained {setting}', flush=True)
        self.prepare_harness()

    def stage_smoke_sources(self, train):
        """Runs in the harness, which carries the Node and Maven the smoke tiers build with."""
        self.harness('python3', '-c', 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import docker_acceptance as a; '
                     'a.stage_smoke_sources(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], Path(sys.argv[5]), Path(sys.argv[6]))',
                     str(CONTROLLER/'ops/build'), str(self.home), str(self.state), train,
                     str(CONTROLLER/'ops/build/maven-train-settings.xml'), str(self.root/'tmp/maven-repository'))

    def admin(self, arguments):
        result = subprocess.run(['docker', 'exec', 'server-resource', '/cedar/app/cedarat.sh', *arguments],
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=900)
        return {'command': ' '.join(arguments), 'returncode': result.returncode, 'output': result.stdout}

    def wait_for_rebuild(self, before, since, timeout=600):
        """The rebuild is queued, then replaces the index behind the alias. A failed one only logs."""
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            if self.index_name() not in (None, before):
                return
            log = subprocess.run(['docker', 'logs', '--since', since, 'server-resource'], text=True, errors='replace',
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout
            if REBUILD_FAILURE in log:
                cause = next((line for line in log.split(REBUILD_FAILURE, 1)[1].splitlines() if line.startswith('! ')), '')
                self.find(f'The search index rebuild stopped: {cause[2:300]}')
                return
            time.sleep(3)
        self.find(f'The search index rebuild did not replace {before} within {timeout} s')

    def restart_services(self, timeout=300):
        """The services cache permissions, so a change made beneath them needs a restart."""
        names = [name for name in subprocess.check_output(['docker', 'ps', '--format', '{{.Names}}'], text=True).split()
                 if name.startswith('server-')]
        subprocess.run(['docker', 'restart', *names], check=True, stdout=subprocess.DEVNULL)
        deadline = time.monotonic()+timeout
        waiting = names
        while waiting and time.monotonic() < deadline:
            time.sleep(3)
            states = subprocess.check_output(['docker', 'inspect', '--format', '{{.Name}} {{.State.Health.Status}}', *names], text=True)
            waiting = [line.split()[0].lstrip('/') for line in states.splitlines() if not line.endswith(' healthy')]
        if waiting:
            raise RuntimeError(f"Not healthy {timeout} s after a restart: {', '.join(waiting)}")

    @staticmethod
    def index_name():
        result = subprocess.run(['docker', 'exec', 'infra-opensearch', 'curl', '-sf', 'http://localhost:9200/_alias/cedar-search'],
                                capture_output=True, text=True)
        return next(iter(json.loads(result.stdout)), None) if result.returncode == 0 else None

    def migrate(self, steps):
        records = self.report.setdefault('migrations', [])
        for step in steps:
            before = self.index_name() if step.get('rebuildsSearch') else None
            since = now()
            for attempt in range(2 if step.get('repeatable') else 1):
                result = self.admin(step['command'])
                failure = migration_failure(result)
                records.append({'command': result['command'], 'runbook': step['runbook'], 'attempt': attempt+1,
                                'failure': failure, 'output': result['output'][-6000:]})
                print(f"  {'✗' if failure else '✓'} {result['command']}{' (again)' if attempt else ''}", flush=True)
                if failure:
                    self.find(f"Migration {result['command']}: {failure}")
            if step.get('rebuildsSearch'):
                self.wait_for_rebuild(before, since)
            if step.get('restartsServices'):
                self.restart_services()

    def logs(self, name):
        target = self.output/'logs'/name
        target.mkdir(parents=True, exist_ok=True)
        secrets = list(json.loads((self.home/'.cedar/ci-secrets.json').read_text()).values())
        for container in subprocess.check_output(['docker', 'ps', '-a', '--format', '{{.Names}}'], text=True).split():
            if CONTAINER.match(container):
                text = subprocess.run(['docker', 'logs', '--tail', '400', container], text=True, errors='replace',
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout
                for value in secrets:
                    text = text.replace(value, '[secret]')
                (target/f'{container}.log').write_text(re.sub(r'(?i)(Bearer\s+)[A-Za-z0-9._-]+', r'\1[redacted]', text))

    # ── the four rehearsals ─────────────────────────────────────────────────

    def upgrade(self, source, target, e2e=False):
        self.report.update(kind='upgrade', source=source, target=target)
        seed, before, after = (self.output/name for name in ('seed.json', 'before.json', 'after.json'))
        self.step('find the images of both trains', lambda: [self.require_images(train) for train in (source, target)] and None)
        self.step(f'install {source}', lambda: self.install(source))
        self.step(f'start {source}', lambda: self.start(source))
        self.step('seed', lambda: self.node('seed.mjs', '--output', seed))
        self.step('inventory before', lambda: self.node('inventory.mjs', '--state', seed, '--output', before))
        self.step('leave queued work behind', lambda: self.node('crossing.mjs', '--state', seed, '--leave'))
        self.step(f'stop {source}', lambda: self.cedarcli('docker', 'stop', 'all'))
        self.step(f'move the tooling to {target}', lambda: self.switch_tooling(target))
        self.step(f'start {target} on the same volumes', lambda: self.start(target))
        self.step('finish the queued work', lambda: self.node('crossing.mjs', '--state', seed, '--finish'))
        self.step('migrate', lambda: self.migrate(migrations_between(source, target, json.loads(MIGRATIONS.read_text()))))
        self.step('inventory after', lambda: self.node('inventory.mjs', '--state', seed, '--output', after))
        if self.step('compare', lambda: self.node('inventory.mjs', '--compare', before, after, '--output',
                                                  self.output/'comparison.json', check=False)):
            self.find('The upgraded stack does not hold what was seeded; see comparison.json')
        if self.step('edit seeded artifacts', lambda: self.node('continue.mjs', '--state', seed, check=False)):
            self.find('Seeded artifacts cannot be edited after the upgrade')
        if self.step('sign in', lambda: self.node('identity.mjs', '--output', self.output/'identity', '--only', 'sessions',
                                                  '--only', 'broker', '--state', seed, check=False)):
            self.find('Sign-in fails after the upgrade; see identity/results.json')
        if e2e:
            self.step('stage the smoke sources', lambda: self.stage_smoke_sources(target))
            if self.step('whole-stack smoke', lambda: self.cedarcli('test', 'e2e', '--train', target, '--train-state',
                                                                    str(self.state), check=False)):
                self.find('The whole-stack smoke fails on the upgraded stack')

    def ensure_running(self, train):
        """Use the stack this host already runs, or boot the train from empty volumes."""
        self.report.update({'target': 'local checkouts', 'frontends': train} if self.local else {'target': train})
        if self.home.exists():
            self.prepare_harness()
            self.step('check the running stack', lambda: self.cedarcli('docker', 'status'))
        elif self.local:
            self.step('install the local checkouts', lambda: self.install(train))
            self.step('build the images', lambda: self.build_images(train))
            self.step('start the local images', lambda: self.start(train))
        else:
            self.step(f'install {train}', lambda: self.install(train))
            self.step(f'start {train}', lambda: self.start(train))

    def faults(self, train, scenarios, seed):
        self.report['kind'] = 'faults'
        self.ensure_running(train)
        arguments = [part for name in scenarios for part in ('--scenario', name)] + (['--seed', seed] if seed else [])
        if self.step('faults', lambda: self.node('faults.mjs', '--output', self.output/'faults', *arguments, check=False)):
            self.find('A fault scenario did not converge; see faults/summary.json')

    def identity(self, train):
        self.report['kind'] = 'identity'
        self.ensure_running(train)
        if self.step('identity', lambda: self.node('identity.mjs', '--output', self.output/'identity', check=False)):
            self.find('An identity check failed; see identity/results.json')

    def search(self, train):
        """The harness refuses a stack that holds any artifact, and checks that it leaves none."""
        self.report['kind'] = 'search'
        self.ensure_running(train)
        if self.step('search', lambda: self.cedarcli('test', 'search', '--live', '--isolated', '--tier', 'all', '--report',
                                                     str(self.output/'search.json'), check=False)):
            self.find('A search on the empty stack failed; see search.json')


def now():
    return datetime.now(timezone.utc).isoformat()


def completed_trains(state):
    return [path.stem for path in (state/'docker/completed').glob('*.json')]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=['upgrade', 'faults', 'identity', 'search'])
    parser.add_argument('--root', type=Path, required=True, help='Directory that will hold the installation')
    parser.add_argument('--state', type=Path, required=True, help='A checkout of the build-trains branch')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--train', help='Release under test; default: the current Docker train')
    parser.add_argument('--from-train', help='Starting release of an upgrade; default: the newest train of the previous release')
    parser.add_argument('--e2e', action='store_true', help='Finish an upgrade with cedarcli test e2e')
    parser.add_argument('--scenario', action='append', default=[], help='Fault scenario; repeat for several; default: all')
    parser.add_argument('--seed', help='Seed that repeats a fault run')
    parser.add_argument('--local', type=Path, help='Search only: a CEDAR home with the tooling checkouts and built jars to '
                        'build the images from, instead of a train\'s')
    args = parser.parse_args(argv)
    if args.local and args.action != 'search':
        parser.error('--local applies to the search rehearsal')
    require_disposable()
    target = args.train or json.loads((args.state/'docker/current.json').read_text())['version']
    rehearsal = Rehearsal(args.root.resolve(), args.state.resolve(), args.output.resolve(),
                          args.local.resolve() if args.local else None)
    try:
        if args.action == 'upgrade':
            rehearsal.upgrade(args.from_train or previous_release(target, completed_trains(args.state)), target, args.e2e)
        elif args.action == 'faults':
            rehearsal.faults(target, args.scenario, args.seed)
        elif args.action == 'search':
            rehearsal.search(target)
        else:
            rehearsal.identity(target)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        rehearsal.find(f'{type(error).__name__}: {error}')
    finally:
        rehearsal.report['finishedAt'] = now()
        rehearsal.report['status'] = 'failed' if rehearsal.report['findings'] else 'passed'
        rehearsal.save()
        if rehearsal.report['findings'] and shutil.which('docker') and rehearsal.home.exists():
            rehearsal.logs(args.action)
    print(f"\n{'FAIL' if rehearsal.report['findings'] else 'PASS'}: {args.action} rehearsal, "
          f"{len(rehearsal.report['findings'])} finding(s)", flush=True)
    return 1 if rehearsal.report['findings'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
