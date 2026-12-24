#!/usr/bin/env python3
"""A separate Docker host for the stack rehearsals, inside this workstation's Docker.

The rehearsals replace volumes and publish CEDAR's fixed ports and container names, so they cannot
share a workstation's Docker with its native stack or its images. This starts Docker inside a
container, where those names, ports and volumes are its own, and marks that host disposable.

  disposable_docker_host.py up
  disposable_docker_host.py rehearse upgrade --output reports/upgrade
  disposable_docker_host.py shell
  disposable_docker_host.py down        # discards the host with everything the rehearsals stored
"""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
import time

NAME = 'cedar-rehearsal-host'
VOLUME = 'cedar-rehearsal-docker'
IMAGE = 'docker:29-dind'
LABEL = 'cedar.rehearsal=1'
CONTROLLER = Path(__file__).resolve().parents[2]
STATE_REPOSITORY = 'https://github.com/metadatacenter/cedar-development.git'
WORK = '/work'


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


def sync():
    """Copy this checkout's tracked and new files, and refresh the train records."""
    files = subprocess.check_output(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=CONTROLLER)
    archive = subprocess.Popen(['tar', '--null', '--no-recursion', '-T', '-', '-cf', '-'], cwd=CONTROLLER, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, env={'COPYFILE_DISABLE': '1', 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'})
    receiver = subprocess.Popen(['docker', 'exec', '-i', NAME, 'sh', '-c',
                                 f'mkdir -p {WORK}/controller && tar -xf - -C {WORK}/controller'], stdin=archive.stdout)
    archive.stdin.write(files)
    archive.stdin.close()
    archive.stdout.close()
    if receiver.wait() or archive.wait():
        raise RuntimeError('Could not copy this checkout into the rehearsal host')
    inside(f'''cd {WORK}
if [ -d build-trains ]; then git -C build-trains fetch --quiet --depth 1 origin build-trains && git -C build-trains reset --quiet --hard FETCH_HEAD
else git clone --quiet --depth 1 --branch build-trains {STATE_REPOSITORY} build-trains; fi''')


def reset():
    """Remove the installation and its containers and volumes, keeping pulled images."""
    inside(f'''containers=$(docker ps -aq); [ -z "$containers" ] || docker rm -f $containers >/dev/null
volumes=$(docker volume ls -q); [ -z "$volumes" ] || docker volume rm $volumes >/dev/null
docker network rm cedarnet >/dev/null 2>&1 || true; rm -rf {WORK}/CEDAR''')


def rehearse(arguments, output, keep):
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
    run.add_argument('rehearsal', choices=['upgrade', 'faults', 'identity'])
    args, passed = parser.parse_known_args()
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
        return rehearse([args.rehearsal, *passed], args.output.resolve(), args.keep)
    return 0


if __name__ == '__main__':
    sys.exit(main())
