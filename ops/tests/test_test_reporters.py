"""The unittest reporter keeps outcomes, subtests and the runner's failing exit code."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'testing'))

import json
import subprocess
import tempfile
import unittest

RUNNER = Path(__file__).resolve().parents[1] / 'testing/run_unittest.py'


class ReporterTest(unittest.TestCase):
    def test_outcomes_survive_failure_without_counting_subtest_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'test_cases.py').write_text('''import unittest
class Cases(unittest.TestCase):
    def test_pass(self): pass
    def test_failure(self): self.fail('actual failure')
    @unittest.skip('deliberate skip')
    def test_skip(self): pass
    def test_subtests(self):
        for value in range(2):
            with self.subTest(value=value): self.assertEqual(value, 0)
    def test_skipped_subtest(self):
        with self.subTest(value=3): self.skipTest('subtest skip')
class BrokenSetup(unittest.TestCase):
    @classmethod
    def setUpClass(cls): raise RuntimeError('setup failed')
    def test_not_run(self): pass
''')
            result = subprocess.run([sys.executable,str(RUNNER),'discover'],cwd=root,capture_output=True,text=True)
            self.assertEqual(1,result.returncode)
            cases = [json.loads(line) for p in (root/'test-reports').glob('*.jsonl') for line in p.read_text().splitlines()]
            self.assertEqual(7,len(cases))
            self.assertEqual(3,sum(c['status']=='failed' for c in cases))
            self.assertFalse(any(c['name'].endswith('test_subtests') or c['name'].endswith('test_skipped_subtest') for c in cases))
            self.assertTrue(any('setup failed' in c['message'] for c in cases))

    def test_vendored_reporters_match_when_sibling_checkout_is_present(self):
        home = RUNNER.parents[3]
        for relative in ('cedar-component-demo/scripts/run_unittest.py','cedar-design-tokens/tools/run_unittest.py','cedar-docker-build/tests/run_unittest.py'):
            p = home/relative
            if p.is_file(): self.assertEqual(RUNNER.read_bytes(),p.read_bytes(),relative)


if __name__ == '__main__':
    unittest.main()
