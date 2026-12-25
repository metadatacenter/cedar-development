"""Which jobs a push gets, including the pushes whose runs were cancelled or failed before it."""
import importlib.util
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE / 'ci_changed_paths.py'
WORKFLOW = HERE.parents[1] / '.github/workflows/release-tooling-ci.yml'
spec = importlib.util.spec_from_file_location('ci_changed_paths', SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

FULL = {'full': 'true', 'conversion': 'false', 'baseline_only': 'false'}
WITH_CONVERSION = {**FULL, 'conversion': 'true'}
DOCUMENTS = {'full': 'false', 'conversion': 'false', 'baseline_only': 'true'}


class PushTest(unittest.TestCase):
    """Pushes to a real repository, read from a clone as shallow as the one CI makes."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self.origin = self.root / 'origin'
        self.git(self.root, 'init', '-q', '-b', 'develop', str(self.origin))
        # GitHub serves any commit by its hash.
        self.git(self.origin, 'config', 'uploadpack.allowAnySHA1InWant', 'true')
        self.passed = self.push({'ops/tool.py': '1', 'ops/GUIDE.md': '1'})

    def git(self, where, *arguments):
        environment = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_SYSTEM': os.devnull}
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.org', *arguments], cwd=where,
                              env=environment, check=True, capture_output=True, text=True).stdout.strip()

    def push(self, files, remove=()):
        for name, text in files.items():
            path = self.origin / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            self.git(self.origin, 'add', name)
        for name in remove:
            self.git(self.origin, 'rm', '-q', name)
        self.git(self.origin, 'commit', '-q', '-m', 'change')
        return self.git(self.origin, 'rev-parse', 'HEAD')

    def choose(self, passed, event='push', depth=2):
        clone = self.root / f'clone-{len(list(self.root.iterdir()))}'
        self.git(self.root, 'clone', '-q', f'--depth={depth}', self.origin.as_uri(), str(clone))
        answer = subprocess.run([sys.executable, str(SCRIPT), 'choose'], cwd=clone, capture_output=True, text=True, check=True,
                                env={**os.environ, 'EVENT_NAME': event, 'LAST_PASS': passed or ''})
        return dict(line.split('=') for line in answer.stdout.splitlines())

    def test_a_document_push_does_not_hide_the_cancelled_code_before_it(self):
        self.push({'ops/tool.py': '2'})
        self.push({'ops/other.py': '1'})
        self.push({'ops/GUIDE.md': '2'})
        self.assertEqual(FULL, self.choose(self.passed))

    def test_a_document_push_after_a_pass_stays_quick(self):
        self.push({'ops/GUIDE.md': '2'})
        self.push({'ops/GUIDE.md': '3', 'ops/build/maven-train.json': '{}'})
        self.assertEqual(DOCUMENTS, self.choose(self.passed))

    def test_a_cancelled_conversion_change_still_gets_the_conversion_audit(self):
        self.push({'ops/artifacts/audit.py': '1'})
        self.push({'ops/tool.py': '2'})
        self.push({'ops/GUIDE.md': '2'})
        self.assertEqual(WITH_CONVERSION, self.choose(self.passed))

    def test_code_renamed_to_a_document_counts_as_code(self):
        self.push({'ops/tool.md': '1'}, remove=['ops/tool.py'])
        self.assertEqual(FULL, self.choose(self.passed))

    def test_everything_runs_when_there_is_nothing_to_compare_with(self):
        self.push({'ops/GUIDE.md': '2'})
        for name, passed in (('no passing run', None), ('a commit that is gone', '0' * 40)):
            with self.subTest(name):
                self.assertEqual(WITH_CONVERSION, self.choose(passed))

    def test_everything_runs_when_asked_by_hand(self):
        self.push({'ops/GUIDE.md': '2'})
        self.assertEqual(WITH_CONVERSION, self.choose(self.passed, event='workflow_dispatch'))

    def test_a_pull_request_is_compared_with_its_base(self):
        self.git(self.origin, 'checkout', '-q', '-b', 'topic')
        self.push({'ops/tool.py': '2'})
        self.push({'ops/GUIDE.md': '2'})
        self.git(self.origin, 'checkout', '-q', 'develop')
        self.git(self.origin, 'merge', '-q', '--no-ff', '-m', 'merge', 'topic')
        self.assertEqual(FULL, self.choose(None, event='pull_request'))


class LastPassTest(unittest.TestCase):
    environment = {'GITHUB_REPOSITORY': 'owner/name', 'GITHUB_REF_NAME': 'develop', 'GITHUB_TOKEN': 'token'}

    def run_of(self, letter, event='push', conclusion='success'):
        return {'head_sha': letter * 40, 'event': event, 'conclusion': conclusion}

    def test_the_newest_passing_run_of_the_branch_is_used(self):
        runs = {'workflow_runs': [self.run_of('a', event='pull_request'), self.run_of('b', conclusion='cancelled'),
                                  self.run_of('c', event='workflow_dispatch'), self.run_of('d')]}
        self.assertEqual('c' * 40, module.last_pass(runs))
        self.assertIsNone(module.last_pass({'workflow_runs': []}))

    def test_github_is_asked_for_passing_runs_of_this_workflow_and_branch(self):
        asked = []

        def opener(request, timeout):
            asked.append(request)
            return io.BytesIO(json.dumps({'workflow_runs': [self.run_of('a')]}).encode())

        self.assertEqual('a' * 40, module.last_pass(module.passing_runs(self.environment, opener)))
        self.assertIn('/repos/owner/name/actions/workflows/release-tooling-ci.yml/runs?branch=develop&status=success', asked[0].full_url)
        self.assertEqual('Bearer token', asked[0].get_header('Authorization'))

    def test_no_answer_from_github_leaves_the_commit_empty(self):
        environment = {**os.environ, **self.environment, 'GITHUB_API_URL': 'http://127.0.0.1:9'}
        answer = subprocess.run([sys.executable, str(SCRIPT), 'last-pass'], env=environment, capture_output=True, text=True)
        self.assertEqual((0, 'commit=\n'), (answer.returncode, answer.stdout))


class WorkflowTest(unittest.TestCase):
    def test_a_failing_script_fails_its_step(self):
        # GitHub's default shell ignores a failure before a pipe. The outputs would be empty, every job would
        # be skipped, and the run would pass having tested nothing.
        lines = [line for line in WORKFLOW.read_text().splitlines() if 'ci_changed_paths.py' in line]
        self.assertEqual(2, len(lines))
        for line in lines:
            self.assertRegex(line, r'run: python3 ops/checks/ci_changed_paths\.py (last-pass|choose) >> "\$GITHUB_OUTPUT"$')

    def test_the_script_names_the_workflow_that_runs_it(self):
        self.assertEqual(WORKFLOW.name, module.WORKFLOW)
        self.assertTrue(re.search(r'^\s+actions: read$', WORKFLOW.read_text(), re.M))


if __name__ == '__main__':
    unittest.main()
