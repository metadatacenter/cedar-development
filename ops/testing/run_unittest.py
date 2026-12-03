"""unittest's normal CLI and verdict, plus incremental per-test monitor records."""
import json
from pathlib import Path
import time
import sys
import unittest
import uuid


class RecordedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        directory = Path.cwd() / 'test-reports'
        directory.mkdir(exist_ok=True)
        self.started=time.monotonic()
        self.subtested=set()
        self.output = directory / ('cedar-cases-unittest-' + uuid.uuid4().hex + '.jsonl')

    def startTest(self, test):
        self.started = time.monotonic()
        super().startTest(test)

    def record(self, test, status, message=''):
        with self.output.open('a') as output:
            output.write(json.dumps({'suite':'Python unittest', 'name':test.id(), 'status':status,
                                    'seconds':time.monotonic()-self.started, 'message':message})+'\n')

    def addSuccess(self, test):
        super().addSuccess(test)
        if test.id() not in self.subtested:self.record(test, 'passed')

    def addFailure(self, test, err):
        super().addFailure(test, err); self.record(test, 'failed', self._exc_info_to_string(err,test))

    def addError(self, test, err):
        super().addError(test, err); self.record(test, 'failed', self._exc_info_to_string(err,test))

    def addSkip(self, test, reason):
        if isinstance(test, unittest.case._SubTest):
            self.subtested.add(test.test_case.id())
        super().addSkip(test, reason); self.record(test, 'skipped', reason)

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err); self.record(test, 'skipped', 'Expected failure')

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test); self.record(test, 'failed', 'Unexpected success')

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        self.subtested.add(test.id())
        self.record(subtest, 'failed' if err else 'passed', self._exc_info_to_string(err,test) if err else '')


class RecordedRunner(unittest.TextTestRunner):
    resultclass = RecordedResult


if __name__ == '__main__':
    sys.path.insert(0, str(Path.cwd()))
    unittest.main(module=None, testRunner=RecordedRunner)
