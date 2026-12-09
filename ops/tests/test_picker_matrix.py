"""The live comparison's explicit LC-MEDIA exception must not mask regressions."""
import importlib.util
from pathlib import Path
import unittest
spec = importlib.util.spec_from_file_location('matrix', Path(__file__).parents[1] / 'terminology/cedar_picker_matrix.py')
matrix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix)

class PickerMatrixTest(unittest.TestCase):
    def setUp(self):
        self.case = dict(category='local empty-search fallback', source='LC-MEDIA', query='audio',
                         target='http://id.loc.gov/vocabulary/mediaTypes/s', mode='values')
        self.term = dict(source='LC-MEDIA', prefLabel='audio', **{'@id': self.case['target']})
    def answer(self, terms, total=None, **extra):
        return dict(status=200, response=dict(collection=terms, totalCount=len(terms) if total is None else total, **extra))
    def test_exact_documented_addition_is_expected(self):
        result = matrix.compare(self.case, self.answer([]), self.answer([self.term]))
        self.assertTrue(result['expectedLocalFallback'])
        self.assertEqual([], result['reviewReasons'])
    def test_missing_target_wrong_target_extra_result_and_partial_count_fail(self):
        for terms in [[], [dict(self.term, **{'@id': 'wrong'})], [self.term, dict(self.term, **{'@id': 'extra'})]]:
            self.assertTrue(matrix.compare(self.case, self.answer([]), self.answer(terms))['reviewReasons'])
        for old in [self.answer([], total=10), self.answer([], countCapped=True), self.answer([dict(self.term, **{'@id': 'old'})])]:
            self.assertTrue(matrix.compare(self.case, old, self.answer([self.term]))['reviewReasons'])
    def test_exception_does_not_apply_to_other_sources(self):
        case = dict(self.case, source='NCIT')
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
