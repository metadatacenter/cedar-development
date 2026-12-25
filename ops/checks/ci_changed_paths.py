#!/usr/bin/env python3
"""Choose which Release tooling CI jobs a push needs, from every file changed since CI last passed.

A new push cancels the run before it. Judging a push by its newest commit alone therefore let a
documentation commit skip the tests of the code pushed just before it, whose own run it had cancelled,
and still pass. The comparison starts at the last commit whose run passed, so a cancelled or failed
run's files count until some later run has tested them.

    ci_changed_paths.py last-pass    print the commit to compare with, as a step output
    ci_changed_paths.py choose       print which jobs to run, as step outputs

Whatever cannot be established runs every job.
"""
import json
import os
import re
import subprocess
import sys
import urllib.request

WORKFLOW = 'release-tooling-ci.yml'
# The runs that test develop itself. A fork's pull request can also come from a branch of that name.
TESTS_THE_BRANCH = {'push', 'workflow_dispatch'}
BASELINES = {'ops/build/frontend-train.json', 'ops/build/maven-train.json', 'ops/build/docker-train.json'}
CONVERSION = ('ops/artifacts/', 'ops/tests/test_cedar_yaml_conversion_audit.py', f'.github/workflows/{WORKFLOW}',
              'ops/checks/ci_changed_paths.py')
EVERYTHING = {'full': True, 'conversion': True, 'baseline_only': False}


def last_pass(runs):
    """The commit of the newest passing run on the branch, from GitHub's answer, newest first."""
    for run in runs.get('workflow_runs', []):
        if run.get('conclusion') == 'success' and run.get('event') in TESTS_THE_BRANCH \
                and re.fullmatch(r'[0-9a-f]{40}', run.get('head_sha') or ''):
            return run['head_sha']
    return None


def passing_runs(environment, opener=urllib.request.urlopen):
    url = (f"{environment.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{environment['GITHUB_REPOSITORY']}"
           f"/actions/workflows/{WORKFLOW}/runs?branch={environment['GITHUB_REF_NAME']}&status=success&per_page=30")
    request = urllib.request.Request(url, headers={
        'Accept': 'application/vnd.github+json', 'Authorization': f"Bearer {environment['GITHUB_TOKEN']}"})
    with opener(request, timeout=20) as answer:
        return json.load(answer)


def git(*arguments):
    return subprocess.run(['git', *arguments], capture_output=True, text=True)


def changed_since(commit):
    """Every path that differs between the commit and HEAD, or None when the commit cannot be read."""
    if git('cat-file', '-e', f'{commit}^{{commit}}').returncode \
            and git('fetch', '--quiet', '--no-tags', '--depth=1', 'origin', commit).returncode:
        return None
    # A rename is a change to both names. Reporting only the new one would hide code renamed to a document.
    difference = git('diff', '--name-only', '--no-renames', '-z', commit, 'HEAD')
    return None if difference.returncode else [path for path in difference.stdout.split('\0') if path]


def jobs_for(paths):
    if not paths:
        return EVERYTHING
    if all(path.endswith('.md') or path == 'license.txt' or path in BASELINES for path in paths):
        return {'full': False, 'conversion': False, 'baseline_only': True}
    return {'full': True, 'conversion': any(path.startswith(CONVERSION) for path in paths), 'baseline_only': False}


def choose(event, passed):
    # A pull request is checked out merged into its base, so its first parent is the base.
    compared = {'pull_request': 'HEAD~1', 'push': passed or None}.get(event)
    paths = changed_since(compared) if compared else None
    print(f"Compared with {compared}: {'unreadable' if paths is None else f'{len(paths)} changed files'}" if compared
          else 'Nothing to compare with', file=sys.stderr)
    for path in (paths or [])[:50]:
        print(f'  {path}', file=sys.stderr)
    return jobs_for(paths)


def main(command, environment=os.environ):
    if command == 'last-pass':
        try:
            commit = last_pass(passing_runs(environment))
        except (OSError, ValueError, KeyError) as problem:
            print(f'::notice::Could not find the last passing run, so every job runs: {problem}', file=sys.stderr)
            commit = None
        print(f"commit={commit or ''}")
    elif command == 'choose':
        for name, needed in choose(environment.get('EVENT_NAME'), environment.get('LAST_PASS')).items():
            print(f"{name}={'true' if needed else 'false'}")
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) == 2 else None)
