"""Every scheduled workflow reports its failure as an issue, its own or the shared one."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

WORKFLOWS = Path(__file__).resolve().parents[2]/'.github/workflows'
REPORTER = WORKFLOWS/'scheduled-failure-issue.yml'


def named(workflow):
    return re.search(r'(?m)^name: *(.+)$', workflow).group(1).strip('\'"')


def listed():
    block = REPORTER.read_text().split('    workflows:\n', 1)[1]
    return re.findall(r'(?m)^      - (.+)$', block.split('\npermissions:', 1)[0])


class ScheduledFailureIssueTest(unittest.TestCase):
    def test_every_scheduled_workflow_is_listed_or_opens_its_own_issue(self):
        texts = [path.read_text() for path in sorted(WORKFLOWS.glob('*.yml')) if path != REPORTER]
        scheduled = [text for text in texts if re.search(r'(?m)^  schedule:', text)]
        self.assertTrue(scheduled)
        silent = {named(text) for text in scheduled if 'gh issue create' not in text}
        self.assertEqual(sorted(silent), listed())

    def report(self, conclusion, existing=''):
        """Run the reporting step against a gh that records what it is asked to write."""
        script = textwrap.dedent(REPORTER.read_text().split('        run: |\n', 1)[1])
        with tempfile.TemporaryDirectory() as folder:
            gh = Path(folder)/'gh'
            gh.write_text('#!/bin/bash\n'
                          'case "$1 $2" in\n'
                          f'  "issue list") echo "{existing}";;\n'
                          '  "api --paginate") echo "- smoke: Run the checks";;\n'
                          '  "run list") echo "2026-12-17 (https://example.org/run)";;\n'
                          '  *) printf "%s\\n" "$*" >> "$WRITES";;\n'
                          'esac\n')
            gh.chmod(0o755)
            writes = Path(folder)/'writes'
            environment = {'PATH': f'{folder}:{os.environ["PATH"]}', 'WRITES': str(writes), 'GH_REPO': 'owner/name',
                           'WORKFLOW_ID': '1', 'WORKFLOW_NAME': 'Nightly (all)', 'RUN_ID': '2', 'BRANCH': 'main',
                           'RUN_URL': 'https://example.org/2', 'CONCLUSION': conclusion}
            subprocess.run(['bash', '-c', script], env=environment, check=True, capture_output=True, text=True)
            return writes.read_text() if writes.exists() else ''

    def test_a_first_failure_opens_an_issue_naming_the_step_and_the_last_pass(self):
        for conclusion in ('failure', 'timed_out', 'startup_failure'):
            with self.subTest(conclusion=conclusion):
                written = self.report(conclusion)
                self.assertTrue(written.startswith(
                    'issue create --title Scheduled workflow is failing: Nightly (all) --body '), written)
                for part in (conclusion, 'https://example.org/2', '- smoke: Run the checks', 'Last passed: 2026-12-17'):
                    self.assertIn(part, written)

    def test_a_further_failure_is_added_to_the_open_issue(self):
        self.assertTrue(self.report('failure', existing='7').startswith('issue comment 7 --body '))

    def test_a_pass_closes_the_open_issue_and_otherwise_writes_nothing(self):
        self.assertTrue(self.report('success', existing='7').startswith('issue close 7 --comment '))
        self.assertEqual('', self.report('success'))
        self.assertEqual('', self.report('cancelled', existing='7'))


if __name__ == '__main__':
    unittest.main()
