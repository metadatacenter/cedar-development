#!/usr/bin/env python3
"""Unit tests for ops/testing/cedar_etag_race.py."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import cedar_etag_race as er


class CedarEtagRaceTest(unittest.TestCase):
    def test_plan_mode_outputs_valid_json(self):
        chunks: list[str] = []
        with patch("sys.stdout") as fake_out:
            fake_out.write.side_effect = chunks.append
            rc = er.main(["--plan", "--concurrency", "6"])
        self.assertEqual(0, rc)
        doc = json.loads("".join(chunks))
        self.assertEqual(6, doc["concurrency"])
        self.assertEqual(24, doc["scenarioCount"])
        ids = {s["id"] for s in doc["scenarios"]}
        self.assertIn("race:template-put", ids)
        self.assertIn("race:publish-vs-edit-1", ids)
        self.assertIn("race:double-publish", ids)
        self.assertIn("race:delete-vs-put", ids)

    def test_etag_revision_parses_representation_suffixes(self):
        self.assertEqual("2", er.etag_revision('"2"'))
        self.assertEqual("2", er.etag_revision('"2-resource-record"'))
        self.assertEqual("2", er.etag_revision('"2-resource-record--gzip"'))
        self.assertEqual("7", er.etag_revision('W/"7-yaml"'))

    def test_evaluate_precondition_pair(self):
        ok = er.evaluate_precondition_pair("p1", "resource", "PUT /x", (428, {}, ""), (412, {}, ""))
        self.assertEqual("pass", ok.outcome)

        bad = er.evaluate_precondition_pair("p2", "resource", "PUT /x", (200, {}, ""), (412, {}, ""))
        self.assertEqual("fail", bad.outcome)

        err = er.evaluate_precondition_pair("p3", "resource", "PUT /x", (428, {}, ""), (500, {}, "boom"))
        self.assertEqual("server_error", err.outcome)

    def test_evaluate_put_race_enforces_single_winner_and_state(self):
        resps = [(412, {}, ""), (200, {"etag": '"2"'}, "{}"), (412, {}, ""), (412, {}, "")]
        ok = er.evaluate_put_race("r1", "resource", "PUT /x", '"1"', resps, lambda idx, et: (idx == 1 and et == '"2"', "ok"))
        self.assertEqual("pass", ok.outcome)

        # Two winners -> lost update failure
        two_wins = [(200, {"etag": '"2"'}, "{}"), (200, {"etag": '"3"'}, "{}"), (412, {}, "")]
        fail = er.evaluate_put_race("r2", "resource", "PUT /x", '"1"', two_wins, lambda _i, _e: (True, ""))
        self.assertEqual("fail", fail.outcome)

        # 500 during race -> server_error
        err = er.evaluate_put_race("r3", "resource", "PUT /x", '"1"', [(200, {"etag": '"2"'}, ""), (500, {}, "err")], lambda _i, _e: (True, ""))
        self.assertEqual("server_error", err.outcome)

    def test_evaluate_publish_vs_edit(self):
        # Publish wins cleanly
        ok_pub = er.evaluate_publish_vs_edit(
            "pe1", "PATCH vs PUT", "Original",
            (200, {"etag": '"2"'}, "{}"),
            [(412, {}, ""), (400, {}, "")],
            {"bibo:status": "bibo:published", "schema:name": "Original"},
            400,
        )
        self.assertEqual("pass", ok_pub.outcome)

        # Both publish and edit win -> critical failure
        both = er.evaluate_publish_vs_edit(
            "pe2", "PATCH vs PUT", "Original",
            (200, {"etag": '"2"'}, "{}"),
            [(200, {"etag": '"3"'}, ""), (412, {}, "")],
            {"bibo:status": "bibo:published", "schema:name": "Mutated"},
            400,
        )
        self.assertEqual("fail", both.outcome)

        # Editor wins cleanly
        ok_edit = er.evaluate_publish_vs_edit(
            "pe3", "PATCH vs PUT", "Original",
            (412, {}, ""),
            [(200, {"etag": '"2"'}, ""), (412, {}, "")],
            {"bibo:status": "bibo:draft", "schema:name": "Edited"},
            None,
        )
        self.assertEqual("pass", ok_edit.outcome)


if __name__ == "__main__":
    unittest.main()
