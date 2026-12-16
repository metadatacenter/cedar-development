from itertools import permutations
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "artifacts"))
from cedar_corpus_instance_verdicts import diagnostic_sample


class DiagnosticSampleTest(unittest.TestCase):
    def test_order_is_stable_even_across_the_cutoff(self):
        errors = [{"message": name} for name in ("d", "a", "c", "b")]
        for order in permutations(errors):
            self.assertEqual(diagnostic_sample({"errors": list(order)}), ["a", "b", "c"])

    def test_missing_errors_and_duplicate_messages(self):
        self.assertEqual(diagnostic_sample({}), [])
        self.assertEqual(diagnostic_sample({"errors": None}), [])
        self.assertEqual(diagnostic_sample({"errors": [{"message": "x"}] * 2}), ["x", "x"])
