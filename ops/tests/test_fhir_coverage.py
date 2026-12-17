"""Synthetic controls for the membership study. Never depend on the downloaded corpus."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'terminology'))
import fhir_coverage as audit
from fhir_members import expansion_match, flagged


class CoverageTest(unittest.TestCase):
    def test_union_preserves_codes_and_distinct_systems(self):
        systems = ['https://example.org/a', 'https://example.org/b']
        codes = [{'code': 'A:B/%'}, {'code': 'A:B/%'}]
        vs = dict(name='Example', description='Synthetic', url='https://example.org/example',
                  version='2.1', compose={'include': [dict(system=s, concept=codes) for s in systems]})
        projected = audit.project(vs, {})
        self.assertEqual('https://example.org/example|2.1', projected['schema:identifier'])
        self.assertEqual(audit.atoms(audit.reverse(projected)), audit.atoms(vs['compose']))
        self.assertEqual(len(audit.atoms(vs['compose'])), 2)

    def test_subtraction_is_only_a_strict_branch_when_no_other_operand_can_admit_root(self):
        system = 'https://example.org/codes'
        group = dict(system=system, filter=[dict(property='concept', op='is-a', value='A')])
        c = dict(include=[group], exclude=[dict(system=system, concept=[dict(code='A')])])
        self.assertEqual(audit.gaps(c), {'is-a', 'subtraction'})
        self.assertTrue(audit.root_only_exclusion(c))
        c['include'].append(dict(system=system))
        self.assertFalse(audit.root_only_exclusion(c))

    def test_dependencies_and_inactive_policy_are_independent(self):
        c = dict(include=[dict(valueSet=['urn:x', 'urn:y'])], inactive=False)
        self.assertEqual(audit.gaps(c), {'date_or_inactive', 'intersection', 'reference'})

    def test_expansion_requires_complete_evidence(self):
        src = dict(url='urn:s', version='1', content='complete', concept=[dict(code='A')])
        exp = dict(contains=[dict(system='urn:s',code='A')], total=1,
                   parameter=[dict(name='version', valueUri='urn:s|1')])
        self.assertEqual(expansion_match(exp, [src]), 'eligible')
        self.assertEqual(expansion_match(dict(exp, total=2), [src]), 'incomplete_or_flagged')
        self.assertEqual(expansion_match(exp, [dict(src, version='2')]), 'source_release_unconfirmed')
        self.assertEqual(expansion_match(exp, [dict(src, content='fragment')]), 'source_release_unconfirmed')

    def test_selection_flags(self):
        self.assertTrue(flagged(dict(property=[dict(code='notSelectable', valueBoolean=True)])))
        self.assertTrue(flagged(dict(property=[dict(code='status', valueCode='retired')])))
        self.assertFalse(flagged(dict(property=[dict(code='status', valueCode='active')])))
