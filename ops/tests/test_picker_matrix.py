"""The live comparison reports lost answers, and its LC-MEDIA exception must not mask regressions."""
import importlib.util
from pathlib import Path
import unittest
spec = importlib.util.spec_from_file_location('matrix', Path(__file__).parents[1] / 'terminology/cedar_picker_matrix.py')
matrix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix)

class PickerMatrixTest(unittest.TestCase):
    def setUp(self):
        self.case = dict(category='local addition', source='LC-MEDIA', query='audio',
                         target='http://id.loc.gov/vocabulary/mediaTypes/s', mode='type')
        self.term = dict(source='LC-MEDIA', prefLabel='audio', **{'@id': self.case['target']})
    def answer(self, terms, total=None, **extra):
        return dict(status=200, response=dict(collection=terms, totalCount=len(terms) if total is None else total, **extra))
    def test_a_target_only_the_new_server_finds_needs_no_review(self):
        self.assertEqual([], matrix.compare(self.case, self.answer([]), self.answer([self.term]))['reviewReasons'])
    def test_a_missing_or_wrong_target_and_a_lost_label_need_review(self):
        for terms in [[], [dict(self.term, **{'@id': 'wrong'})]]:
            self.assertTrue(matrix.compare(self.case, self.answer([]), self.answer(terms))['reviewReasons'])
        old = self.answer([dict(self.term, **{'@id': 'old'})])
        self.assertTrue(matrix.compare(self.case, old, self.answer([self.term]))['reviewReasons'])
    def test_a_fallback_control_requires_the_same_answers_in_the_same_order(self):
        case = dict(self.case, category='fallback control', target=None)
        self.assertEqual([], matrix.compare(case, self.answer([self.term]), self.answer([self.term]))['reviewReasons'])
        self.assertTrue(matrix.compare(case, self.answer([]), self.answer([self.term]))['reviewReasons'])
    def test_source_backed_lc_media_detail_addition_is_explicit(self):
        row = dict(source='LC-MEDIA', iri=self.case['target'], old=dict(status=404),
                   new=dict(status=200, response=dict(self.term, ontology='LC-MEDIA', type='OntologyClass')))
        self.assertTrue(matrix.expected_local_selection_addition(row))
        self.assertFalse(matrix.selection_requires_review(row))
        for patch in [dict(prefLabel='wrong'), {'@id': 'wrong'}, dict(type='Value')]:
            changed = dict(row, new=dict(status=200, response=dict(row['new']['response'], **patch)))
            self.assertTrue(matrix.selection_requires_review(changed))
        self.assertTrue(matrix.selection_requires_review(dict(row, source='OTHER')))
        self.assertTrue(matrix.selection_requires_review(dict(row, old=dict(status=500))))
    def test_bioportal_escaped_probe_contains_literal_backslash_quote(self):
        probe = next(p for p in matrix.PROBES if p[0] == 'escaped label')
        self.assertIn('\\"', probe[2])
if __name__ == '__main__': unittest.main()
