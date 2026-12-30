"""The paired constraint gate must separate a new failure from one the old server already had."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('gate', Path(__file__).parents[1] / 'terminology/cedar_constraint_gate.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def check(old, new):
    return dict(oldPass=old, newPass=new)


def row(kind, target, artifacts=1, acronym='CADSR-VS'):
    return dict(kind=kind, acronym=acronym, target=target, nArtifacts=artifacts, seenIn=artifacts,
                valueConstraints=dict(ontologies=[], branches=[], valueSets=[], classes=[]))


class ClassifyTest(unittest.TestCase):
    def test_each_verdict(self):
        self.assertEqual('pass', gate.classify([check(True, True), check(True, True)]))
        self.assertEqual('regression', gate.classify([check(True, True), check(True, False)]))
        self.assertEqual('improvement', gate.classify([check(False, True), check(True, True)]))
        self.assertEqual('bothFail', gate.classify([check(False, False), check(True, False)]))
        self.assertEqual('mixed', gate.classify([check(True, False), check(False, True)]))

    def test_a_one_sided_server_error_is_not_a_comparison(self):
        def answered(old, new, old_status, new_status):
            return dict(check(old, new), old=dict(status=old_status), new=dict(status=new_status))
        # The old server's 503 hid the new server's 404, which would otherwise read as bothFail.
        self.assertEqual('unavailable', gate.classify([answered(True, False, 200, 404),
                                                       answered(False, False, 503, 404)]))
        self.assertEqual('unavailable', gate.classify([answered(False, True, None, 200)]))
        # The same provider failure on both sides compares like with like.
        self.assertEqual('bothFail', gate.classify([answered(False, False, 502, 502)]))
        self.assertEqual('pass', gate.classify([answered(True, True, 200, 200)]))


class ProbeTest(unittest.TestCase):
    def test_class_detail_must_name_the_target_and_membership_must_pass(self):
        probes = gate.probes(row('class', 'http://example.org/a', acronym='EX'))
        detail, membership = (p[3] for p in probes)
        self.assertTrue(detail({'status': 200, 'response': {'@id': 'http://example.org/a'}}))
        self.assertFalse(detail({'status': 200, 'response': {'@id': 'http://example.org/b'}}))
        self.assertTrue(membership({'status': 200, 'response': {'status': 'passed'}}))
        self.assertFalse(membership({'status': 200, 'response': {'status': 'unavailable'}}))

    def test_an_ontology_search_must_return_terms(self):
        search = gate.probes(row('ontology', ''))[-1][3]
        self.assertFalse(search({'status': 200, 'response': {'collection': []}}))
        self.assertTrue(search({'status': 200, 'response': {'collection': [{}]}}))


if __name__ == '__main__':
    unittest.main()
