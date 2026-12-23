import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'terminology'))
import cedar_refresh_review as review


class CandidateReviewTest(unittest.TestCase):
    def test_identity_includes_provider_target_and_active_version(self):
        for backend, target in [('bioportal', '2'), ('obofoundry', 'digest')]:
            source = dict(acronym='A', backend=backend)
            entry = dict(source=dict(acronym='A', provider=backend, version='old'), result=dict(upstream=target))
            before = dict(source, version_id='old')
            after = dict(source, version_id='new')
            event = dict(after, id='e', submission_id=2, raw_file_hash='digest', status='succeeded', kind='ingest')
            proof = dict(acronym='A', eventId='e', oldVersion='old', version='new')
            review.verify(entry, before, event, after, proof)
            for pos in range(3):
                rows = [before, event, after]
                rows[pos] = dict(rows[pos], source_system='agroportal')
                with self.assertRaisesRegex(ValueError, 'Source identity mismatch'):
                    review.verify(entry, *rows, proof)
            with self.assertRaisesRegex(ValueError, 'BioPortal-addressed'):
                review.verify(dict(entry, source=dict(entry['source'], sourceSystem='bioportal-current')),
                              before, event, after, proof)
            for invalid in (dict(event, backend='other'), dict(event, status='failed'), dict(event, id='other'),
                            dict(event, submission_id=3, raw_file_hash='stale')):
                with self.assertRaises(ValueError):
                    review.verify(entry, before, invalid, after, proof)
            with self.assertRaises(ValueError):
                review.verify(entry, dict(before, version_id='moved'), event, after, proof)

    def test_counts_losses_separately_from_changes_to_retained_terms(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, new = Path(tmp) / 'old', Path(tmp) / 'new'
            for path in (old, new):
                db = sqlite3.connect(path)
                db.executescript("""
                    CREATE TABLE concept (id INTEGER PRIMARY KEY, iri TEXT, pref_label TEXT);
                    CREATE TABLE definition (concept_id INTEGER);
                    CREATE TABLE ontology_property (iri TEXT);
                    INSERT INTO concept VALUES (1, 'shared', 'old');
                """)
                if path == old:
                    db.executescript("""
                        INSERT INTO concept VALUES (2, 'lost', 'lost');
                        INSERT INTO definition VALUES (1), (2);
                        INSERT INTO ontology_property VALUES ('property');
                    """)
                else:
                    db.executescript("""
                        UPDATE concept SET pref_label='new';
                        INSERT INTO concept VALUES (3, 'http://org.semanticweb.owlapi/error#Error1', 'Error1');
                    """)
                db.close()
            self.assertEqual(review.compare(old, new), dict(previousClasses=2, candidateClasses=2,
                removed=1, removedProperties=1, lostDefinitions=1, changedLabels=1, parserErrors=1))
