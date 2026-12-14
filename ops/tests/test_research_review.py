"""Evidence review must preserve original observations and incomplete mapping states."""
from contextlib import closing
from io import StringIO
import json
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import cedar_biosample_review as review
import cedar_observation_audit as audit
import cedar_observations as observations
import cedar_ontology_delta as delta
from cedar_usage_index import SCHEMA, encoded, insert


class StreamingDelta(unittest.TestCase):
    def test_merge_emits_changed_rows_once_and_respects_both_ends(self):
        old = [("a","old",0,None), ("b","B",0,None), ("d",None,0,None)]
        new = [("b","Bee",1,"x"), ("c","new",0,None), ("d",None,0,None), ("e","E",0,None)]
        out = StringIO()
        summary = delta.merge(iter(old),iter(new),out)
        self.assertEqual(dict(before=3,after=4,added=2,removed=1,shared=2,
                              labelsChanged=1,metadataChanged=1),summary)
        items = list(map(json.loads,out.getvalue().splitlines()))
        self.assertEqual(["a","b","c","e"],[row["iri"] for row in items])
        self.assertEqual("x",items[1]["after"]["replacedBy"])
        self.assertEqual("shared",items[1]["membership"])
        self.assertEqual(3,delta.merge(iter(old),iter([]),StringIO())["removed"])
        self.assertEqual(0,delta.merge(iter([]),iter([]),StringIO())["shared"])

    def test_unions_actions_and_unknown_bindings_remain_outside_the_comparison(self):
        source = dict(acronym="EX")
        self.assertEqual("eligible",delta.selected(dict(ontologies=[source]),"EX"))
        self.assertEqual("eligible",delta.selected(dict(ontologies=[dict(source,version="latest")]),"EX"))
        for vc in (dict(ontologies=[dict(source,version="old")]),dict(ontologies=[source,source]),
                   dict(ontologies=[source],classes=[{}]),dict(ontologies=[source],actions=[{}]),
                   dict(ontologies=[dict(source,sourceSystem="custom")]),dict(ontologies=[dict(source,version={})])):
            self.assertNotEqual("eligible",delta.selected(vc,"EX"))

    def test_distinct_losing_records_across_fields_and_repeated_values(self):
        with closing(sqlite3.connect(":memory:")) as left, closing(sqlite3.connect(":memory:")) as right:
            for db, iri in ((left,"x"),(right,"y")):
                db.execute("CREATE TABLE concept(iri TEXT PRIMARY KEY)")
                db.execute("INSERT INTO concept VALUES(?)",(iri,))
            left.executescript(SCHEMA)
            right.executescript(observations.SCHEMA)
            field = {"_valueConstraints":{"ontologies":[{"acronym":"EX"}],"defaultValue":{"termUri":"x"}}}
            template = {"@id":"t","properties":{"a":field,"b":field}}
            insert(left,"template","t",encoded(template).encode(),None)
            right.execute("INSERT INTO record VALUES(1,1,'joined',NULL)")
            for n, fp in left.execute("SELECT field,fingerprint FROM field_occurrence"):
                right.execute("INSERT INTO coded_field VALUES(?,1,'/','[]',?)",(n,fp))
                right.executemany("INSERT INTO answer VALUES(1,?,'[]',?,?,'coded')",
                                  [(n,0,"x"),(n,1,"x"),(n,2,"y")])
            impact = delta.impact(left,right,"EX",left,right)
            self.assertEqual(1,impact["losingRecords"])
            self.assertEqual({"lost":4,"gained":2},impact["values"])
            self.assertEqual(["included -> excluded"]*2,[f["default"] for f in impact["fields"]])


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
