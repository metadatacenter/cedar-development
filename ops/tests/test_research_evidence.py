"""Offline research regression fixtures, including an isolated refresh directory."""
from collections import defaultdict
from contextlib import closing, nullcontext
import fcntl
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import cedar_observations as obs
import cedar_branch_offers as offers
import cedar_context_replay as context
import cedar_staged_impact as staged
import cedar_research_queue as queue
import cedar_research_replay as replay
import cedar_usage_index as usage
from cedar_usage_index import digest, encoded, file_digest, open_index


class BranchOffers(unittest.TestCase):
    def test_typed_search_and_browse_keep_order_and_separate_policy(self):
        rows = [{"@id": iri} for iri in ("b","a","c")]
        def post(route, body):
            self.assertEqual(route,"integrated-search" if "inputText" in body else "integrated-retrieve")
            offset = body["offset"]
            return dict(currentOffset=offset, totalCount=3, collection=rows[offset:offset+2])
        for query in (None,"example"):
            page = offers.walk(post, {}, query, limit=2)
            self.assertEqual(["b","a","c"], page["identifiers"])
            result = offers.compare(page,dict(status="complete",members={"root":[],"a":[]}),"root")
            self.assertEqual(dict(rootReturned=False,returnedOutsidePolicy=["b","c"],membersNotReturned=["root"]),result)

    def test_capped_pages_and_incomplete_expansions_never_certify_absence(self):
        page = offers.walk(lambda *_: dict(currentOffset=0,totalCount=1,countCapped=True,
                                           collection=[{"@id":"child"}]), {}, None)
        result = offers.compare(page, dict(status="partial",members={}), "root")
        self.assertEqual("partial",page["status"])
        self.assertEqual([None]*3,list(result.values()))
        for bad in (dict(totalCount=1,currentOffset=0,collection=[]),
                    dict(totalCount=2,currentOffset=0,collection=[{"@id":"a"}]*2),
                    dict(totalCount=1,currentOffset=2,collection=[{"@id":"x"}])):
            with self.assertRaises(ValueError):
                offers.walk(lambda *_: bad, {}, "example")


class Observations(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(obs.SCHEMA)
        self.layout = ({"schema": {1}, "ambiguous": {1, 2}}, defaultdict(list), set())
        for i, key in enumerate(("tissue", "cell", "repeat"), 1):
            pointer = "/properties/group~1a/items/properties/" + key + ("/items" if i == 3 else "")
            path = obs.steps(pointer)
            self.layout[1][1].append((i, path))
            self.db.execute("INSERT INTO coded_field VALUES(?,?,?,?,?)",
                            (i, 1, pointer, encoded(path[:-1]), "fingerprint"))

    def add(self, n, groups, template="schema", captured="schema"):
        raw = encoded({"schema:isBasedOn":template,"group/a":groups}).encode()
        obs.index_instance(self.db,self.layout,n,{"sha256":digest(raw),"template":captured},raw)

    def test_repetitions_are_isolated_and_literal_content_is_discarded(self):
        self.add(1,[{"tissue":{"@id":"lung"},"cell":{"@id":"a"},
                     "repeat":[{"@id":"x"},{"@id":"y"}]},
                    {"tissue":{"@id":"skin"},"cell":{"@id":"b"},
                     "repeat":[{"@value":"sensitive"}]}])
        self.assertEqual([(None,"lung","a"),(None,"skin","b")],list(context.pairs(self.db,1,2)))
        self.assertEqual([],list(context.pairs(self.db,1,3)))
        self.assertNotIn("sensitive", "\n".join(self.db.iterdump()))
        self.assertEqual((6,1),self.db.execute("SELECT sum(status='coded'),sum(status='uncoded') FROM answer").fetchone())

    def test_unjoined_records_are_not_used(self):
        for n, source in enumerate(["unknown","ambiguous"],1):
            self.add(n,[],source,source)
        self.add(3,[],"schema","different")
        obs.index_instance(self.db,self.layout,4,{},None)
        self.assertEqual(4,obs.summarize(self.db)["unresolvedJoins"])
        self.assertEqual(0,self.db.execute("SELECT count(*) FROM answer").fetchone()[0])

    def test_same_value_twice_is_one_losing_record_and_partial_is_unknown(self):
        self.add(1,[{"repeat":[{"@id":"x"},{"@id":"x"},{"@id":"y"}]}])
        comparison={"before":{"status":"complete","members":{"x":[]}},
                    "after":{"status":"complete","members":{"y":[]}}}
        result,losses=obs.field_effects(self.db,3,comparison)
        self.assertEqual({"lost":2,"gained":1},result["values"])
        self.assertEqual({1},losses)
        comparison["after"]["status"]="partial"
        result,losses=obs.field_effects(self.db,3,comparison)
        self.assertEqual({"unresolved":3},result["values"])
        self.assertFalse(losses)

    def test_cardinality_mismatch_is_separate_from_absence(self):
        self.add(1,[{"tissue":[{"@id":"x"}],"repeat":{"@id":"y"}}])
        self.assertEqual({"malformed":2,"missing":1},obs.summarize(self.db)["values"])

    def test_cross_scope_and_changed_evidence_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            mf = dict(corpus="shared",input={"scope":"different"},inventory={"logicalDigest":"inv"},kind="template")
            hashes = {}
            for name in ("fields.jsonl","evaluations.jsonl"):
                (folder/name).write_text("")
                hashes[name] = file_digest(folder/name)
            report = dict(manifest=mf,run=digest(encoded(mf).encode()),results=hashes)
            (folder/"manifest.json").write_text(encoded(report))
            dbfile = folder/"test.sqlite"
            with closing(sqlite3.connect(dbfile)) as db:
                db.executescript(obs.SCHEMA)
                db.execute("INSERT INTO metadata VALUES('id','shared',?,'{}')",
                           (encoded(dict(inventory="inv",scope="original")),))
                db.commit()
            with self.assertRaisesRegex(ValueError,"scope"):
                obs.impact(dbfile,folder,folder)
            (folder/"fields.jsonl").write_text("changed")
            with self.assertRaisesRegex(ValueError,"evidence"):
                obs.impact(dbfile,folder,folder)

    def test_groups_never_teach_themselves(self):
        # A group's answer appears nowhere else. Leakage of even one copy makes it seen.
        rows = [(str(i),"tissue",str(i)) for i in range(100) for _ in range(2)]
        result = context.experiment(rows)
        self.assertEqual(200,result["unseen"])
        self.assertEqual(0,result["scores"]["tissue"]["top3"])
        self.assertEqual(result,context.experiment(rows))
        self.assertEqual(200,context.experiment(rows,support=1000)["fallback"])

    def test_abstention_keeps_all_cases_in_the_primary_denominator(self):
        rows = [(str(i), "tissue" if i < 99 else "rare", "same") for i in range(100)]
        result = context.experiment(rows)
        self.assertEqual(1, result["fallbackHits"])
        self.assertEqual(100, result["pairedTop3"]["both"])
        self.assertEqual(1, result["scores"]["tissue"]["top3"])
        abstain = result["scores"]["abstain"]
        self.assertEqual((99, .99, .99, 1), (abstain["issued"], abstain["coverage"],
                                            abstain["top3"], abstain["top3WhenIssued"]))
        never = context.experiment(rows, support=1000)["scores"]["abstain"]
        self.assertIsNone(never["top3WhenIssued"])
        self.assertIsNone(never["mrrWhenIssued"])
        self.assertEqual(0, never["top3"])

    def test_reviewed_groups_hold_out_whole_studies_and_compare_identical_cases(self):
        rows = [(i, f"proxy-{i}", "tissue", f"answer-{i//3}") for i in range(301)]
        group_ids = {i: digest(str(i//3).encode()) for i in range(300)}
        results, missing = context.compare_splits(rows, group_ids, 2, 5, 50)
        self.assertEqual(1, missing)
        self.assertEqual({300}, {r["n"] for r in results.values()})
        self.assertEqual(300, results["reviewed"]["unseen"])
        self.assertEqual(0, results["reviewed"]["overlap"]["exposedCases"])
        for method in ("record", "accession"):
            self.assertGreater(results[method]["overlap"]["splitGroups"], 0)
            self.assertEqual(300 - results[method]["unseen"], results[method]["overlap"]["exposedCases"])
        self.assertNotIn(group_ids[1], encoded(results))
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            context.compare_splits(rows, {1:"only"}, 2, 5, 50)

    def test_group_map_is_bound_to_the_observation_generation_and_local_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "groups.json"
            data = dict(observations="id",database="bytes",unit="study",groups=[[1,"a"*64]])
            path.write_text(encoded(data))
            groups, details = context.grouping(path, "id", "bytes", {1})
            self.assertEqual({1:"a"*64},groups)
            self.assertEqual(file_digest(path),details["digest"])
            for changes in (dict(database="different"),dict(unit="unsupported"),
                            dict(groups=data["groups"]*2),dict(groups=[[2,"b"*64]]),
                            dict(groups=[[1,"sensitive"]]),dict(groups=[[True,"a"*64]])):
                path.write_text(encoded({**data,**changes}))
                with self.assertRaises(ValueError):
                    context.grouping(path, "id", "bytes", {1})


class Staging(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        self.catalog=root/"catalog.sqlite"
        self.state=root/"catalog.sqlite.refresh"
        pending=self.state/"candidates"/"work"
        pending.mkdir(parents=True)
        schema="""
          CREATE TABLE snapshot(acronym,version_id,backend,file_hash,submission_id,released_at,file_path,format);
          CREATE TABLE version_tag(acronym,version_id,tag);
          CREATE TABLE ingest_event(acronym,version_id,status,raw_file_path,raw_file_hash,backend,kind,completed_at,submission_id);
          INSERT INTO ingest_event(acronym,version_id,status,raw_file_path) VALUES('EX','next','succeeded','raw');
        """
        for directory,v in [(root,"old"),(pending,"next")]:
            with closing(sqlite3.connect(directory/"catalog.sqlite")) as db:
                db.executescript(schema)
                db.execute("INSERT INTO snapshot VALUES('EX',?,'bioportal','hash',5,'today','data','OWL')",(v,))
                db.execute("INSERT INTO version_tag VALUES('EX',?,'latest')",(v,))
                db.commit()
            (directory/"data").write_bytes(v.encode())
        (pending/"raw").write_bytes(b"source")
        fingerprint=digest("\n".join(["EX","old",*(file_digest(pending/k) for k in
                           ("catalog.sqlite","data","raw"))]).encode())
        self.directory=pending.rename(pending.with_name(fingerprint))
        self.entry=dict(source=dict(acronym="EX",version="old",provider="bioportal",rawHash="hash",submission=5,format="OWL"),
                        result=dict(status="Review",candidate="next",upstream="5",approval=None))
        self.update()

    def update(self):
        with closing(sqlite3.connect(self.state/"state.sqlite")) as db:
            db.execute("CREATE TABLE IF NOT EXISTS checks(acronym PRIMARY KEY,entry)")
            db.execute("INSERT OR REPLACE INTO checks VALUES('EX',?)",(json.dumps(self.entry),))
            db.commit()

    def second_copy(self):
        folder = shutil.copytree(self.directory, self.directory.with_name("work"))
        (folder / "data").write_bytes(b"second extraction")
        fingerprint = digest("\n".join(["EX", "old", *(file_digest(folder / k) for k in
                              ("catalog.sqlite", "data", "raw"))]).encode())
        return folder.rename(folder.with_name(fingerprint))

    def test_ambiguous_review_requires_verified_selection_even_when_raw_data_matches(self):
        old = dict(binding=staged.resolve(self.catalog, "EX"), summary={})
        other = self.second_copy()
        result = staged.candidates(self.catalog, "EX")
        self.assertEqual(sorted([self.directory.name, other.name]), [r["fingerprint"] for r in result["candidates"]])
        self.assertEqual(1, len({r["raw"] for r in result["candidates"]}))
        self.assertEqual(2, len({r["sqlite"] for r in result["candidates"]}))
        with self.assertRaisesRegex(ValueError, "found 2"):
            staged.current(self.catalog, old)
        for invalid in ("0"*64, other.name[:8], "../work", ""):
            with self.assertRaises(ValueError):
                staged.resolve(self.catalog, "EX", invalid)
        chosen = staged.resolve(self.catalog, "EX", other.name)
        self.assertEqual(file_digest(other / "data"), chosen["candidate"]["sqlite"])
        self.entry["result"].update(status="Ready", validationRevision=1, approval=self.directory.name)
        self.update()
        with self.assertRaisesRegex(ValueError, "found 0"):
            staged.current(self.catalog, dict(binding=chosen, summary={}))
        self.assertEqual(self.directory.name, staged.resolve(self.catalog, "EX")["candidate"]["fingerprint"])

    def test_matching_history_blocks_even_an_explicit_choice(self):
        with closing(sqlite3.connect(self.catalog)) as db:
            db.execute("INSERT INTO snapshot VALUES('EX','next','bioportal','hash',3,'then','past','OWL')")
            db.commit()
        self.assertEqual("history", staged.candidates(self.catalog, "EX")["collision"])
        with self.assertRaisesRegex(ValueError, "history"):
            staged.resolve(self.catalog, "EX", self.directory.name)

    def test_content_uses_exact_iris_instead_of_local_database_keys(self):
        path = self.catalog.parent / "data"
        path.write_bytes(b"")
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
              CREATE TABLE concept(id INTEGER PRIMARY KEY,iri TEXT,pref_label TEXT,obsolete INTEGER,replaced_by TEXT);
              CREATE TABLE edge(child_id INTEGER,parent_id INTEGER,source_pred TEXT);
              INSERT INTO concept VALUES(1,'root','same',0,NULL),(2,'leaf','same',0,NULL);
              INSERT INTO edge VALUES(2,1,'subclass');
            """)
            def read():
                db.commit()
                return staged.content(self.catalog, "EX", replay.snapshot(self.catalog, "EX", "old"))
            original = read()
            db.execute("UPDATE concept SET id=5 WHERE id=1")
            db.execute("UPDATE edge SET parent_id=5")
            self.assertEqual(original, read())
            db.execute("UPDATE edge SET source_pred='equivalentClass:genus'")
            self.assertNotEqual(original["edges"], read()["edges"])
            db.execute("UPDATE concept SET pref_label=NULL WHERE id=2")
            self.assertNotEqual(original["concepts"], read()["concepts"])

    def test_overlay_leaves_both_original_catalogs_unchanged(self):
        originals=[self.catalog,self.directory/"catalog.sqlite",self.state/"state.sqlite"]
        before=list(map(file_digest,originals))
        binding=staged.resolve(self.catalog,"EX")
        copy=self.catalog.parent/"private.sqlite"
        staged.overlay(self.catalog,binding,copy)
        with closing(open_index(copy)) as db:
            self.assertEqual({"old","next"},{row[0] for row in db.execute("SELECT version_id FROM snapshot")})
            self.assertEqual(("old",),db.execute("SELECT version_id FROM version_tag").fetchone())
        self.assertEqual(before,list(map(file_digest,originals)))

    def test_replaced_bytes_invalidate_current_receipt(self):
        receipt={"binding":staged.resolve(self.catalog,"EX"),"summary":{}}
        (self.directory/"data").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            staged.current(self.catalog,receipt)

    def test_changed_live_baseline_invalidates_current_receipt(self):
        receipt={"binding":staged.resolve(self.catalog,"EX"),"summary":{}}
        (self.catalog.parent/"data").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            staged.current(self.catalog,receipt)

    def test_wrong_approval_and_unrelated_check_do_not_select_a_candidate(self):
        self.entry["result"].update(status="Ready",approval=self.directory.name)
        self.update()
        with self.assertRaisesRegex(ValueError,"revalidation"):
            staged.resolve(self.catalog,"EX")
        self.entry["result"].update(validationRevision=1,approval="0"*64)
        self.update()
        with self.assertRaises(ValueError):
            staged.resolve(self.catalog,"EX")
        self.entry["result"]["approval"]=self.directory.name
        self.update()
        self.assertEqual("Ready",staged.resolve(self.catalog,"EX")["status"])
        self.entry["result"]["status"]="Current"
        self.update()
        with self.assertRaises(ValueError):
            staged.resolve(self.catalog,"EX")

    def test_repackaging_invalidates_old_source_even_if_version_is_unchanged(self):
        with closing(sqlite3.connect(self.catalog)) as db:
            db.execute("INSERT INTO ingest_event VALUES('EX','old','succeeded','a','new','bioportal','ingest','today',6)")
            db.commit()
        with self.assertRaisesRegex(ValueError, "stale"):
            staged.resolve(self.catalog,"EX")
        self.entry["source"].update(rawHash="new", submission=6)
        self.update()
        self.assertEqual("new", staged.resolve(self.catalog,"EX")["source"]["rawHash"])

    def make_queue(self, select=()):
        root = self.catalog.parent
        folder = root / "drafts"
        folder.mkdir()
        (folder / "a.json").write_text(encoded({"properties": {"a": {"_valueConstraints":
            {"branches": [{"acronym":"EX", "uri":"root"}]}}}}))
        usage.build(root / "index", "private", folder=folder)
        jar = root / "fake.jar"
        jar.write_bytes(b"evaluator")
        def evaluate(**kwargs):
            side = dict(status="complete", members={}, diagnostics=[], sources=[], checks={}, coverage=None)
            return dict(before=side, after=side, difference=dict(status="complete", added=[], removed=[],
                        labelsChanged=[], pathsChanged=[], shared=[], metadataChanged=[]))
        self.worker = self.enterContext(patch.object(replay, "evaluator", side_effect=lambda *args: nullcontext(evaluate)))
        return queue.Queue(self.catalog, root / "index/active.sqlite", jar, root / "reports", "private",
                           ["EX"], "INCLUSIVE", [], select=select)

    def test_queue_keeps_selected_copy_and_never_substitutes_a_survivor(self):
        second = self.second_copy()
        q = self.make_queue([("EX", second.name)])
        first = q.step("work")["EX"]
        self.assertEqual(first, q.step("current")["EX"])
        receipt = q.output / (first["receipt"] + ".json")
        self.assertEqual(second.name, json.loads(receipt.read_text())["binding"]["selectedFingerprint"])
        q.selected.clear()
        self.assertEqual("blocked", q.step("poll")["EX"]["status"])
        q.selected["EX"] = self.directory.name
        following = q.step("work")["EX"]
        self.assertNotEqual(first["event"], following["event"])
        self.assertNotEqual(first["receipt"], following["receipt"])
        (self.directory / "raw").write_bytes(b"changed")
        self.assertEqual("blocked", q.step("poll")["EX"]["status"])
        staged.check(self.catalog, receipt)

    def test_queue_rejects_selection_outside_the_watch_list(self):
        for selection in ([("OTHER", self.directory.name)], [("EX", "short")], [("EX", self.directory.name)]*2):
            with self.assertRaisesRegex(ValueError, "fingerprint"):
                queue.Queue(self.catalog, None, None, None, "scope", ["EX"], "INCLUSIVE", [], select=selection)

    def test_queue_deduplicates_rechecks_and_withdraws(self):
        q = self.make_queue()
        self.assertEqual("pending",q.step("poll")["EX"]["status"])
        first = q.step("work")
        self.assertEqual("current",first["EX"]["status"])
        self.entry["checked"] = 1000
        self.update()
        self.assertEqual(first,q.step("work"))
        self.assertEqual(first,q.step("current"))
        self.assertEqual(1,self.worker.call_count)
        self.entry["result"]["status"]="Current"
        self.update()
        with self.assertRaisesRegex(ValueError,"No verified"):
            q.step("current")
        self.assertEqual("inactive",q.step("poll")["EX"]["status"])
        self.assertTrue((q.output/(first["EX"]["receipt"]+".json")).exists())

    def test_queue_rejects_stale_scope_policy_candidate_and_corrupt_evidence(self):
        q = self.make_queue()
        first = q.step("work")["EX"]
        file = q.output / "runs" / first["run"] / "fields.jsonl"
        file.write_text("tampered")
        with self.assertRaisesRegex(ValueError, "No verified"):
            q.step("current")
        q.policy = "DESCENDANTS"
        self.assertNotEqual(first["event"],q.step("work")["EX"]["event"])
        (self.directory/"raw").write_bytes(b"tampered")
        self.assertEqual("blocked",q.step("poll")["EX"]["status"])
        q.scope = "someone else"
        with self.assertRaisesRegex(ValueError,"scope"):
            q.step("current")
        self.assertEqual({},json.loads(q.path.read_text()))

    def test_queue_recovers_after_failure_and_refuses_midflight_generation_change(self):
        q = self.make_queue()
        with patch.object(staged,"analyze",side_effect=RuntimeError("stop")), self.assertRaises(RuntimeError):
            q.step("work")
        self.assertEqual("failed",json.loads(q.path.read_text())["EX"]["status"])
        with (q.output / "worker.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                q.step("work")
        original = staged.analyze
        def swap(**kwargs):
            result = original(**kwargs)
            folder = self.catalog.parent/"drafts"
            (folder/"b.json").write_text((folder/"a.json").read_text())
            usage.build(q.database.parent, q.scope, folder=folder)
            return result
        with patch.object(staged,"analyze",side_effect=lambda catalog, **kw: swap(catalog=catalog, **kw)):
            with self.assertRaisesRegex(ValueError, "changed during"):
                q.step("work")
        self.assertNotIn("receipt",json.loads(q.path.read_text())["EX"])
        new = q.step("work")["EX"]
        self.assertEqual(1,new["attempts"])
        self.assertEqual("current",new["status"])


if __name__ == "__main__":
    unittest.main()
