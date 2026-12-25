#!/usr/bin/env python3
"""A separate Docker host for the stack rehearsals, inside this workstation's Docker.

The rehearsals replace volumes and publish CEDAR's fixed ports and container names, so they cannot
share a workstation's Docker with its native stack or its images. This starts Docker inside a
container, where those names, ports and volumes are its own, and marks that host disposable.

  disposable_docker_host.py up
  disposable_docker_host.py rehearse upgrade --output reports/upgrade
  disposable_docker_host.py rehearse search --local --output reports/search
  disposable_docker_host.py shell
  disposable_docker_host.py down        # discards the host with everything the rehearsals stored
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from cedar_stack_rehearsal import TOOLING, image_version

NAME = 'cedar-rehearsal-host'
VOLUME = 'cedar-rehearsal-docker'
IMAGE = 'docker:29-dind'
LABEL = 'cedar.rehearsal=1'
CONTROLLER = Path(__file__).resolve().parents[2]
STATE_REPOSITORY = 'https://github.com/metadatacenter/cedar-development.git'
WORK = '/work'
LOCAL = f'{WORK}/local'
STAMP_CHECK = '''
import json, sys
from pathlib import Path
from org.metadatacenter.smoke_gate import stamp_findings
jars, heads = json.load(sys.stdin)
print(json.dumps([finding for name, jar in jars.items() for finding in stamp_findings(name, Path(jar), name, heads.get)]))
'''


def docker(*arguments, check=True, capture=False, **options):
    return subprocess.run(['docker', *arguments], check=check, text=True, capture_output=capture, **options)


def inside(script, *arguments, check=True, tty=False):
    return docker('exec', *(['-it'] if tty else []), NAME, 'bash', '-euo', 'pipefail', '-c', script, 'bash', *arguments, check=check)


def running():
    result = docker('inspect', '--format', '{{.State.Running}}', NAME, check=False, capture=True)
    return result.returncode == 0 and result.stdout.strip() == 'true'


def up():
    if not running():
        if docker('inspect', NAME, check=False, capture=True).returncode == 0:
            docker('start', NAME)
        else:
            docker('volume', 'create', '--label', LABEL, VOLUME, capture=True)
            docker('run', '--detach', '--privileged', '--name', NAME, '--hostname', 'cedar-rehearsal', '--label', LABEL,
                   '--env', 'DOCKER_TLS_CERTDIR=', '--volume', f'{VOLUME}:/var/lib/docker', IMAGE, capture=True)
    for _ in range(60):
        if docker('exec', NAME, 'docker', 'info', check=False, capture=True).returncode == 0:
            break
        time.sleep(1)
    else:
        raise RuntimeError(f'Docker did not start inside {NAME}')
    docker('exec', NAME, 'apk', 'add', '--no-cache', '--quiet', 'bash', 'curl', 'git', 'python3', 'tar')
    inside(f'mkdir -p {WORK}; touch /etc/cedar-disposable-host; sysctl -qw vm.max_map_count=262144 || true')
    print(f'{NAME} is ready')


def git(checkout, *arguments):
    return subprocess.check_output(['git', *arguments], cwd=checkout, text=True)


def checkout_files(checkout):
    """A checkout's tracked and new files, as they stand."""
    listed = git(checkout, 'ls-files', '--cached', '--others', '--exclude-standard', '-z').split('\0')
    return [name for name in listed if name and os.path.lexists(checkout/name)]


def send(source, names, target):
    """Copy the named files, relative to source, into a directory of the rehearsal host."""
    archive = subprocess.Popen(['tar', '--null', '--no-recursion', '--no-xattrs', '-T', '-', '-cf', '-'], cwd=source,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               env={'COPYFILE_DISABLE': '1', 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'})
    # Git refuses a repository that another user owns, so the files become the host's own.
    receiver = subprocess.Popen(['docker', 'exec', '-i', NAME, 'sh', '-c', 'mkdir -p "$1" && tar --no-same-owner -xf - -C "$1"',
                                 'sh', target], stdin=archive.stdout)
    archive.stdin.write('\0'.join(map(str, names)).encode())
    archive.stdin.close()
    archive.stdout.close()
    if receiver.wait() or archive.wait():
        raise RuntimeError(f'Could not copy {source} into the rehearsal host')


def sync():
    """Copy this checkout's tracked and new files, and refresh the train records."""
    send(CONTROLLER, checkout_files(CONTROLLER), f'{WORK}/controller')
    inside(f'''cd {WORK}
if [ -d build-trains ]; then git -C build-trains fetch --quiet --depth 1 origin build-trains && git -C build-trains reset --quiet --hard FETCH_HEAD
else git clone --quiet --depth 1 --branch build-trains {STATE_REPOSITORY} build-trains; fi''')


def built_jars(home):
    """The jar each server image runs, and the admin tool's, by repository."""
    version = image_version(home)
    services = re.findall(r'^  server-([a-z]+):$', (home/'cedar-docker-deploy/cedar-microservices/docker-compose.yml').read_text(), re.M)
    jars = {f'cedar-{name}-server': f'cedar-{name}-server-application/target/cedar-{name}-server-application-{version}.jar'
            for name in services}
    return {**jars, 'cedar-admin-tool': f'target/cedar-admin-tool-{version}.jar'}


def stale_jars(home, jars):
    """Why the built jars are not the checkouts' code, by the release gate's own reading of their stamps."""
    findings = [f'{repository} has no jar at {home/repository/jar}' for repository, jar in jars.items()
                if not (home/repository/jar).is_file()]
    if findings:
        return findings
    heads = {checkout.parent.name: (git(checkout.parent, 'rev-parse', 'HEAD').strip(), 'the checkout at')
             for checkout in home.glob('cedar-*/.git')}
    # The command line's own environment holds the packages the gate imports.
    result = subprocess.run([str(home/'cedar-cli/.venv/bin/python'), '-c', STAMP_CHECK], cwd=home/'cedar-cli', check=True, text=True,
                            input=json.dumps([{name: str(home/name/jar) for name, jar in jars.items()}, heads]), stdout=subprocess.PIPE)
    return json.loads(result.stdout)


def sync_local(home):
    """Copy the tooling checkouts as they stand, with their commits, and the jars built beside them."""
    jars = built_jars(home)
    findings = stale_jars(home, jars)
    if findings:
        raise SystemExit('Run cedarcli build java first:\n  '+'\n  '.join(findings))
    inside(f'rm -rf {LOCAL}')
    for repository in TOOLING:
        checkout = CONTROLLER if repository == 'cedar-development' else home/repository
        send(checkout, checkout_files(checkout), f'{LOCAL}/{repository}')
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory)/'history'
            subprocess.run(['git', 'clone', '--quiet', '--depth', '1', '--no-checkout', checkout.as_uri(), str(history)], check=True)
            send(history, [path.relative_to(history) for path in (history/'.git').rglob('*')], f'{LOCAL}/{repository}')
        inside('git -C "$1" reset --quiet', f'{LOCAL}/{repository}')
    send(home, [f'{repository}/{jar}' for repository, jar in jars.items()], LOCAL)


def reset():
    """Remove the installation and its containers and volumes, keeping pulled images."""
    inside(f'''containers=$(docker ps -aq); [ -z "$containers" ] || docker rm -f $containers >/dev/null
volumes=$(docker volume ls -q); [ -z "$volumes" ] || docker volume rm $volumes >/dev/null
docker network rm cedarnet >/dev/null 2>&1 || true; rm -rf {WORK}/CEDAR''')


def rehearse(arguments, output, keep, home=None):
    if home:
        sync_local(home)
        arguments = [*arguments, '--local', LOCAL]
    sync()
    if not keep:
        reset()
    result = inside(f'cd {WORK}; rm -rf output; exec python3 controller/ops/testing/cedar_stack_rehearsal.py "$@" '
                    f'--root {WORK} --state {WORK}/build-trains --output {WORK}/output', *arguments, check=False)
    output.mkdir(parents=True, exist_ok=True)
    docker('cp', f'{NAME}:{WORK}/output/.', str(output), check=False)
    print(f'Evidence: {output}')
    return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('up')
    sub.add_parser('sync')
    sub.add_parser('reset')
    sub.add_parser('shell')
    sub.add_parser('down')
    run = sub.add_parser('rehearse', help='Run cedar_stack_rehearsal.py inside the host; its options pass through')
    run.add_argument('--output', type=Path, required=True)
    run.add_argument('--keep', action='store_true', help='Use the stack the last rehearsal left running')
    run.add_argument('--local', action='store_true', help='Search only: build the backend from the checkouts and jars under '
                     'CEDAR_HOME instead of running a train')
    run.add_argument('rehearsal', choices=['upgrade', 'faults', 'identity', 'search'])
    args, passed = parser.parse_known_args()
    if args.action == 'rehearse' and args.local and (args.keep or args.rehearsal != 'search'):
        parser.error('--local starts a new stack for the search rehearsal')
    if passed and args.action != 'rehearse':
        parser.error('unrecognized arguments: '+' '.join(passed))
    if args.action == 'down':
        docker('rm', '--force', '--volumes', NAME, check=False, capture=True)
        docker('volume', 'rm', VOLUME, check=False, capture=True)
        return 0
    up()
    if args.action == 'sync':
        sync()
    elif args.action == 'reset':
        reset()
    elif args.action == 'shell':
        return inside('exec bash', check=False, tty=True).returncode
    elif args.action == 'rehearse':
        home = Path(os.environ.get('CEDAR_HOME') or CONTROLLER.parent) if args.local else None
        return rehearse([args.rehearsal, *passed], args.output.resolve(), args.keep, home)
    return 0


if __name__ == '__main__':
    sys.exit(main())
