"""Acceptance-tool regressions: distinguish search policy from lost selectable terms."""
import importlib.util
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


def load(name):
    path = Path(__file__).resolve().parents[1] / 'terminology' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


matrix = load('cedar_picker_matrix')
freshness = load('cedar_catalog_freshness')


class PickerComparisonTest(unittest.TestCase):
    def term(self, iri='urn:heart', label='heart', definition='A muscular organ'):
        return {'@id': iri, 'source': 'UBERON', 'prefLabel': label, 'definition': definition}

    def response(self, terms, total=None):
        return {'status': 200, 'response': {'collection': terms,
                'totalCount': len(terms) if total is None else total}}

    def compare(self, old, new, **kwargs):
        case = dict(target='urn:heart', query='heart', mode='type', category='preferred label')
        case.update(kwargs)
        return matrix.compare(case, old, new)['reviewReasons']

    def test_total_count_change_alone_is_not_regression(self):
        terms = [self.term()]
        self.assertEqual([], self.compare(self.response(terms, 9000), self.response(terms, 1)))

    def test_offered_target_missing_locally_is_regression(self):
        self.assertTrue(self.compare(self.response([self.term()]), self.response([])))

    def test_target_below_first_ten_is_regression(self):
        others = [self.term('urn:' + str(i), 'other ' + str(i)) for i in range(10)]
        self.assertTrue(self.compare(self.response([self.term()]), self.response(others + [self.term()])))

    def test_definition_loss_is_regression(self):
        self.assertIn('definition lost for shared old top-ten result',
                      self.compare(self.response([self.term()]), self.response([self.term(definition=None)])))

    def test_fallback_order_change_is_flagged(self):
        a, b = self.term(), self.term('urn:other', 'other')
        self.assertIn('BioPortal fallback returned different ordered identifiers',
                      self.compare(self.response([a, b]), self.response([b, a]), category='fallback control'))

    def test_failed_baseline_cannot_pass(self):
        self.assertTrue(self.compare({'status': 503}, self.response([self.term()])))

    def test_successful_search_and_lookup_do_not_hide_failed_membership(self):
        def request(base, key, path, params=None, body=None):
            if path.endswith('/validate-term'):
                return {'status': 200, 'response': {'status': 'failed' if base == 'new' else 'passed'}}
            return self.response([self.term()])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            key, output = root / 'key', root / 'result.json'
            key.write_text('fixture-only')
            argv = ['matrix', '--old-url', 'old', '--new-url', 'new',
                    '--old-key', str(key), '--new-key', str(key), '--output', str(output),
                    '--section', 'freshness', '--fail-on-regression']
            with patch.object(matrix.sys, 'argv', argv), patch.object(matrix, 'request', request), \
                    patch.object(matrix, 'FRESHNESS_PROBES', [('UBERON', 'heart', 'urn:heart')]), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as error:
                matrix.main()
            self.assertEqual(1, error.exception.code)
            result = json.loads(output.read_text())
            self.assertEqual(0, result['reviewCount'])
            self.assertEqual(0, result['selectionReviewCount'])
            self.assertEqual(1, result['membershipReviewCount'])
            self.assertNotIn('fixture-only', output.read_text())


class CatalogFreshnessTest(unittest.TestCase):
    def test_upload_only_obi_release_does_not_replace_searchable_release(self):
        result = freshness.select_searchable([
            {'submissionId': 67, 'submissionStatus': ['UPLOADED']},
            {'submissionId': 66, 'submissionStatus': ['UPLOADED', 'RDF', 'INDEXED']},
            {'submissionId': 65, 'submissionStatus': ['ARCHIVED']}])
        self.assertEqual(66, result['submissionId'])
        self.assertEqual(67, result['latestUploadedSubmissionId'])

    def test_graph_and_search_version_disagreement_requires_review(self):
        result = freshness.select_searchable([
            {'submissionId': 3, 'submissionStatus': ['UPLOADED', 'RDF']},
            {'submissionId': 2, 'submissionStatus': ['RDF', 'INDEXED']}])
        self.assertIn('error', result)
        self.assertNotIn('submissionId', result)

    def test_missing_processing_status_never_assumed_searchable(self):
        self.assertIn('error', freshness.select_searchable([{'submissionId': 99}]))

    def test_processing_error_never_promoted(self):
        self.assertIn('error', freshness.select_searchable([
            {'submissionId': 2, 'submissionStatus': ['RDF', 'INDEXED', 'ERROR_INDEXED']}]))

    def test_separate_diff_failure_does_not_hide_searchable_release(self):
        result = freshness.select_searchable([
            {'submissionId': 2, 'submissionStatus': ['RDF', 'INDEXED', 'ERROR_DIFF']}])
        self.assertEqual(2, result['submissionId'])
        self.assertEqual(['ERROR_DIFF'], result['nonblockingProcessingErrors'])

    def test_submission_order_does_not_control_selection(self):
        rows = [{'submissionId': i, 'submissionStatus': ['RDF', 'INDEXED']} for i in [2, 5, 3]]
        self.assertEqual(5, freshness.select_searchable(rows)['submissionId'])

    def inspect(self, local, upstream=154, backend='bioportal'):
        with patch.object(freshness, 'latest', return_value={'submissionId': upstream}):
            return freshness.inspect({'acronym': 'NCIT', 'backend': backend,
                                      'observedSubmission': local}, 'unused')['status']

    def test_old_submission_is_stale_even_after_reextraction(self):
        self.assertEqual('behind_upstream', self.inspect(150))

    def test_matching_submission(self):
        self.assertEqual('same_submission', self.inspect(154))

    def test_other_provider_ids_are_not_comparable(self):
        self.assertEqual('different_provider_unverified', self.inspect(154, backend='obofoundry'))

    def test_missing_provenance_is_not_current(self):
        self.assertEqual('local_provenance_unverified', self.inspect(None))

    def test_upstream_failure_is_not_current(self):
        with patch.object(freshness, 'latest', return_value={'error': 'HTTP 429'}):
            self.assertEqual('upstream_unverified', freshness.inspect(
                {'acronym': 'NCIT', 'backend': 'bioportal', 'observedSubmission': 154}, 'unused')['status'])


if __name__ == '__main__':
    unittest.main()
