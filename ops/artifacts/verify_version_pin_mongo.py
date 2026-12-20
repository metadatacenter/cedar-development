#!/usr/bin/env python3
"""Run explicitly with PyMongo and mongod installed. Never connect to an existing database."""

import pathlib
import socket
import sqlite3
from contextlib import closing
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from bson import BSON, Int64
from pymongo import MongoClient
from pymongo.synchronous.collection import Collection

import test_cedar_version_pin_cutover as fixtures


class MongoRecoveryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="pin-recovery-")
        cls.addClassCleanup(directory.cleanup)
        root = pathlib.Path(directory.name).resolve()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.uri = f"mongodb://127.0.0.1:{port}/?directConnection=true"
        server = subprocess.Popen(["mongod", "--dbpath", str(root), "--port", str(port),
                                   "--bind_ip", "127.0.0.1", "--nounixsocket",
                                   "--logpath", str(root / "server.log"), "--wiredTigerCacheSizeGB", "0.25"],
                                  stdout=subprocess.DEVNULL)
        cls.addClassCleanup(server.wait, timeout=20)
        cls.addClassCleanup(server.terminate)
        cls.client = MongoClient(cls.uri, serverSelectionTimeoutMS=8000)
        cls.addClassCleanup(cls.client.close)
        opts = cls.client.admin.command("getCmdLineOpts")["parsed"]
        if server.poll() is not None or pathlib.Path(opts["storage"]["dbPath"]).resolve() != root:
            raise RuntimeError("Could not establish the identity of the temporary MongoDB")

    def setUp(self):
        fixture = fixtures.VersionPinCutoverTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.tool = fixture.cutover
        self.mapping = self.tool.load_mapping(fixture.mapping_path, fixture.catalog_path)
        self.backup = fixture.tmp / "backup"
        self.db = self.client[self._testMethodName]
        self.docs = self.db.templates
        for name in self.tool.COLLECTIONS:
            self.db.create_collection(name)
        self.docs.insert_many([self.doc("a"), self.doc("b")])

    @staticmethod
    def doc(key):
        return {"_id": key, "_cedarRevision": Int64(3), "@id": "urn:test:" + key,
                "_valueConstraints": {"values": [{"sourceAcronym": "BFO",
                                                   "version": {"id": fixtures.V1_BFO}}]}}

    def apply(self):
        return self.tool.run_mongo(self.uri, self.db.name, self.mapping, apply=True, backup_dir=self.backup)

    def rollback(self, **kwargs):
        return self.tool.rollback_mongo(self.uri, self.db.name, self.backup, **kwargs)

    def edit_at_write(self, after=False):
        original = Collection.replace_one

        def write(collection, condition, replacement, **options):
            def edit():
                self.docs.update_one({"_id": "b"}, {"$set": {"added": "preserve"}})
            if condition["_id"] == "b" and not after:
                edit()
            result = original(collection, condition, replacement, **options)
            if condition["_id"] == "b" and after:
                edit()
            return result

        return patch.object(Collection, "replace_one", write)

    def test_catalog_preflight_and_idempotent_joint_recovery(self):
        catalog = self.mapping.catalog_path
        saved = catalog.with_name("before.sqlite")
        shutil.copyfile(catalog, saved)
        with closing(sqlite3.connect(saved)) as db, db:
            db.execute("DELETE FROM snapshot_content_cutover")
        before = saved.read_bytes()
        result = self.tool.run_mongo(self.uri, self.db.name, self.mapping, apply=True,
                                     backup_dir=self.backup, catalog_backup=saved)
        self.assertFalse(result.errors)
        saved.write_bytes(b"bad backup")
        self.assertTrue(self.rollback(catalog_path=catalog, catalog_backup=saved).errors)
        self.assertEqual(4, self.docs.find_one({"_id": "a"})["_cedarRevision"])
        saved.write_bytes(before)
        for count in (2, 0):
            restored = self.rollback(catalog_path=catalog, catalog_backup=saved)
            self.assertFalse(restored.errors)
            self.assertEqual(count, restored.restored_documents)
            self.assertEqual(before, catalog.read_bytes())

    def test_all_collections_and_exact_recovery(self):
        for name in self.tool.COLLECTIONS[1:]:
            self.db[name].insert_one(self.doc(name))
        self.assertEqual(6, self.apply().verified_documents)
        self.assertEqual(6, self.rollback().restored_documents)
        for name in self.tool.COLLECTIONS:
            for doc in self.db[name].find({}):
                self.assertEqual(BSON.encode(self.doc(doc["_id"])), BSON.encode(doc))
        self.assertEqual(0, self.rollback().restored_documents)

    def test_added_field_prevents_overwrite_and_first_write_recovers(self):
        with self.edit_at_write():
            self.assertTrue(self.apply().errors)
        self.assertEqual(1, self.rollback().restored_documents)
        self.assertEqual(self.doc("a"), self.docs.find_one({"_id": "a"}))
        self.assertEqual("preserve", self.docs.find_one({"_id": "b"})["added"])

    def test_postwrite_edit_is_not_accepted_as_the_intended_image(self):
        with self.edit_at_write(after=True):
            self.assertTrue(self.apply().errors)
        self.assertTrue(self.rollback().errors)
        self.assertEqual(4, self.docs.find_one({"_id": "a"})["_cedarRevision"])
        self.assertEqual("preserve", self.docs.find_one({"_id": "b"})["added"])

    def test_crash_after_write_before_progress_record(self):
        state = self.tool._state

        def stop(directory, n, phase):
            if phase == "applied":
                raise SystemExit("simulated process loss")
            state(directory, n, phase)

        with patch.object(self.tool, "_state", stop), self.assertRaises(SystemExit):
            self.apply()
        self.assertEqual(1, self.rollback().restored_documents)
        self.assertEqual(self.doc("a"), self.docs.find_one({"_id": "a"}))

    def test_rollback_race_is_detected_and_can_be_resumed(self):
        self.assertFalse(self.apply().errors)
        with self.edit_at_write():
            self.assertTrue(self.rollback().errors)
        self.assertEqual("preserve", self.docs.find_one({"_id": "b"})["added"])
        self.docs.update_one({"_id": "b"}, {"$unset": {"added": 1}})
        self.assertEqual(1, self.rollback().restored_documents)

    def test_wrong_target_and_deletion_are_refused_before_any_restore(self):
        self.assertFalse(self.apply().errors)
        self.assertTrue(self.tool.run_mongo(self.uri, "absent", self.mapping).errors)
        wrong = self.client["different"]
        for name in self.tool.COLLECTIONS:
            wrong.create_collection(name)
        self.assertTrue(self.tool.rollback_mongo(self.uri, wrong.name, self.backup).errors)
        self.assertEqual(0, wrong.templates.count_documents({}))
        self.docs.delete_one({"_id": "b"})
        self.assertTrue(self.rollback().errors)
        self.assertIsNone(self.docs.find_one({"_id": "b"}))
        self.assertEqual(4, self.docs.find_one({"_id": "a"})["_cedarRevision"])


if __name__ == "__main__":
    unittest.main()
