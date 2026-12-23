#!/usr/bin/env python3
"""Unit tests for ops/testing/cedar_multi_race.py."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import cedar_multi_race as mr


class CedarMultiRaceTest(unittest.TestCase):
    def test_plan_mode_outputs_valid_json(self):
        chunks: list[str] = []
        with patch("sys.stdout") as fake_out:
            fake_out.write.side_effect = chunks.append
            rc = mr.main(["--plan"])
        self.assertEqual(0, rc)
        doc = json.loads("".join(chunks))
        self.assertEqual(8, doc["scenarioCount"])

    def test_evaluate_folder_cycle_race(self):
        ok = mr.evaluate_folder_cycle_race("c1", [(200, {}, ""), (400, {}, "")], [(200, "/a/b"), (200, "/b")])
        self.assertEqual("pass", ok.outcome)

        cycle = mr.evaluate_folder_cycle_race("c2", [(200, {}, ""), (200, {}, "")], [(200, "/a"), (200, "/b")])
        self.assertEqual("fail", cycle.outcome)
        self.assertIn("CYCLE", cycle.detail)

        err = mr.evaluate_folder_cycle_race("c3", [(500, {}, "boom"), (400, {}, "")], [(200, "/a"), (200, "/b")])
        self.assertEqual("server_error", err.outcome)

    def test_evaluate_delete_vs_create_race(self):
        del_ok = mr.evaluate_delete_vs_create_race("d1", (204, {}, ""), [(404, {}, ""), (404, {}, "")], 404, set(), [])
        self.assertEqual("pass", del_ok.outcome)

        orphan = mr.evaluate_delete_vs_create_race("d2", (204, {}, ""), [(201, {}, ""), (404, {}, "")], 404, set(), ["f-1"])
        self.assertEqual("fail", orphan.outcome)
        self.assertIn("ORPHAN", orphan.detail)

        child_ok = mr.evaluate_delete_vs_create_race("d3", (400, {}, ""), [(201, {}, ""), (201, {}, "")], 200, {"f-1", "f-2"}, ["f-1", "f-2"])
        self.assertEqual("pass", child_ok.outcome)

    def test_evaluate_competing_moves(self):
        ok = mr.evaluate_competing_moves("m1", [(412, {}, ""), (200, {}, ""), (412, {}, "")], ["D0", "D1", "D2"], True)
        self.assertEqual("pass", ok.outcome)

        two = mr.evaluate_competing_moves("m2", [(200, {}, ""), (200, {}, "")], ["D0", "D1"], True)
        self.assertEqual("fail", two.outcome)


if __name__ == "__main__":
    unittest.main()
