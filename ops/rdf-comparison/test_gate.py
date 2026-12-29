"""Failure controls for the offline RDF gate. These need neither Node nor a running stack."""
import json
from pathlib import Path
import tempfile
import unittest

import fixtures
from compare import compare, failed, gate_expectations, verify_inventory


class Export:
    """Stand in for a bridge after canonicalization. Each line represents one statement."""

    def __init__(self, text):
        self.text = text

    def ask(self, request):
        if 'action' in request:
            return {'canonical': request.get('nquads', request.get('turtle'))}
        if self.text is None:
            return dict(ok=False, turtleOk=False, inputUnchanged=True)
        return dict(ok=True, turtleOk=True, inputUnchanged=True,
                    nquads=self.text, canonical=self.text, turtle=self.text, turtleCanonical=self.text)


class GateTest(unittest.TestCase):
    def test_graphs_must_agree_and_have_the_required_size(self):
        records = [dict(group='cee-stored-fixture', id='cee-' + case, source={})
                   for case in ('001', '030', '071')]
        gate_expectations(records, dict(source={}, template={}))
        stored, empty, malformed, designer = records
        graph = ''.join(f'quad {n}\n' for n in range(120))

        def rejects(record, first, second):
            return failed(compare(record, Export(first), Export(second)))

        self.assertFalse(rejects(designer, graph, graph))
        self.assertTrue(rejects(designer, graph, graph.replace('quad 1', 'changed')))
        self.assertTrue(rejects(designer, graph[:-10], graph[:-10]))
        self.assertTrue(rejects(stored, None, None))
        self.assertTrue(rejects(stored, '', ''))
        self.assertFalse(rejects(empty, '', ''))
        self.assertTrue(rejects(empty, graph, graph))
        self.assertFalse(rejects(malformed, None, None))
        self.assertTrue(rejects(malformed, graph, graph))
        self.assertTrue(rejects(malformed, None, graph))

    def test_no_turtle_mutation_or_canonicalization_failure_can_pass(self):
        for key in ('turtleContract', 'turtleParity', 'javaTurtleParity'):
            self.assertTrue(failed({'status': 'equal', key: False}))
        for engine in ('cee', 'titanium'):
            self.assertTrue(failed({'status': 'both-reject', engine: {'inputUnchanged': False}}))
        self.assertTrue(failed({'status': 'comparison-error'}))

    def test_inventory_rejects_missing_duplicate_and_drifted_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = fixtures.cases()
            for relative in ('cedar-model-validation-library/src/test/resources/rdf/corpus.json',
                             'cedar-embeddable-editor/harness/fixtures/rdf-corpus.json'):
                path = root / relative
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(cases))
            stored = [f'{i:03}' for i in range(1, 57)] + ['086']
            inventory = [dict(case, group='synthetic') for case in cases]
            inventory += [dict(id='cee-' + key, group='cee-stored-fixture') for key in stored]
            inventory += [dict(id='cee-rendered-' + key, group='cee-rendered-fixture')
                          for key in stored if key not in ('004', '086')]
            verify_inventory(root, inventory)
            for broken in (inventory[1:], inventory[:-1], inventory[:-1] + [inventory[-2]],
                           [r for r in inventory if r['id'] != 'cee-004']):
                with self.assertRaises(ValueError):
                    verify_inventory(root, broken)
            cases[0]['source'] = {}
            path.write_text(json.dumps(cases))
            with self.assertRaisesRegex(ValueError, 'fixtures differ'):
                verify_inventory(root, inventory)
