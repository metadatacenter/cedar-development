"""Evidence review must preserve original observations and incomplete mapping states."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import cedar_biosample_review as review
import cedar_observation_audit as audit
from cedar_usage_index import SCHEMA, encoded, insert


class ShapeEvidence(unittest.TestCase):
    def test_one_bad_repeated_parent_can_affect_many_slots(self):
        one = [("group/a", True), ("first", False)]
        two = [("group/a", True), ("second", True)]
        data = {"group/a":{"first":{"@id":"a"}, "second":[{"@id":"b"}]}}
        mismatch = (("group/a",), 0, "objectForArray")
        self.assertEqual(mismatch, audit.mismatch(data, one, ()))
        self.assertEqual(mismatch, audit.mismatch(data, two, ()))
        self.assertEqual((("group/a","first"),1,"arrayForSingleton"),
                         audit.mismatch({"group/a":[{},{"first":[{}]}]},one,(1,)))
        old = {"properties":{"group/a":{"type":"array","items":{"properties":{"second":{}}}}}}
        self.assertEqual("sameCardinality",audit.prior_shape(old,one,0))
        self.assertEqual("differentCardinality",audit.prior_shape(old,two,1))
        self.assertEqual("noComparablePath",audit.prior_shape(old,one,1))

    def test_only_explicit_previous_version_and_exact_key_path(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(SCHEMA)
            def template(key, prev, multiple):
                field = {"_valueConstraints":{"branches":[{"acronym":"A","uri":"urn:x"}]}}
                child = {"type":"array","items":field} if multiple else field
                body = {"@id":key,"pav:previousVersion":prev,"properties":{"a/b":child}}
                insert(db,"template",key,encoded(body).encode(),None)
            template("old",None,False)
            template("current","old",True)
            template("unlinked",None,True)
            pointer = "/properties/a~1b/items"
            self.assertEqual("differentCardinality",audit.previous_status(db,2,pointer,0))
            self.assertEqual("noPreviousVersion",audit.previous_status(db,3,pointer,0))
            self.assertEqual("noComparablePath",audit.previous_status(db,2,"/properties/other",0))


class MappingEvidence(unittest.TestCase):
    def test_approved_overlay_preserves_original_counts_and_unknown_codes(self):
        counts = {review.ROOT:2,"child":4,"unknown":10,"other":3,"outside":1}
        known = {review.ROOT,"child","outside"}
        decision = dict(original="unknown",target="child",decision="equivalent",evidence="curated fixture")
        links = review.approved(dict(selection="s",decisions=[decision]),"s",counts.keys()-known,
                                {"child":dict(obsolete=False)})
        self.assertEqual(10, counts["unknown"])
        exact = review.coverage(counts,known,{"child"},{})
        overlay = review.coverage(counts,known,{"child"},links)
        self.assertEqual(dict(included=6,excluded=1,unresolved=13),exact["both"])
        self.assertEqual(dict(included=16,excluded=1,unresolved=3),overlay["both"])
        self.assertEqual(2,overlay["root"]["included"])
        self.assertEqual(14,overlay["descendants"]["included"])
        self.assertEqual(20,sum(overlay["both"].values()))

    def test_cross_release_unreviewed_duplicate_and_obsolete_targets_rejected(self):
        row = dict(original="source",target="valid",decision="equivalent",evidence="fixture")
        targets = {"valid":dict(obsolete=False), "obsolete":dict(obsolete=True)}
        for selection, decisions in [("expired",[row]),("s",[row,row]),("s",[dict(row,decision="similar")]),
                ("s",[dict(row,original="alreadyKnown")]),("s",[dict(row,evidence=" ")]),
                ("s",[dict(row,target="unknown")]),("s",[dict(row,target="obsolete")])]:
            with self.assertRaises(ValueError):
                review.approved(dict(selection=selection,decisions=decisions),"s",{"source"},targets)

    def test_matching_text_never_creates_a_mapping(self):
        label = {"rdfs:label":" SENSITIVE "}
        self.assertEqual("matchesLabel", review.label_status(label,[dict(labels={"sensitive"})]))
        self.assertEqual("differentLabel", review.label_status(label,[dict(labels={"different"})]))
        self.assertEqual("noSource", review.label_status(label,[]))
        self.assertEqual("noRecordedLabel", review.label_status({},[]))
        self.assertEqual({}, review.approved(dict(selection="s",decisions=[]),"s",{"unknown"},{}))


if __name__ == "__main__":
    unittest.main()
